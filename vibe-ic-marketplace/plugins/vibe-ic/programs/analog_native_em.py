#!/usr/bin/env python3
"""Grade native OP/TRAN interconnect currents against source-provided PDK limits.

Settings contain limits_source (the PDF copy/hash receipt), magic_tech (the
actual extraction technology, local or in the selected container), and cases.
Each case supplies receipt, geometry and optional unit_binding/spice paths.
An optional same-layout native pv_receipt enables conservative sheet-tile
density bounds below the foundry's drawn-width regime; it cannot approve a
subminimum drawn wire or turn an excessive bound into a measured violation.
These are ordinary measured inputs. This module does not resimulate a DUT or
turn selected cases/windows into a whole-mission acceptance claim.
"""
from __future__ import annotations

import argparse
import collections
import gzip
import json
import math
import os
from pathlib import Path
import re
import shlex
import subprocess
import struct
import sys
import uuid
from fractions import Fraction

import numpy as np

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))


def _read(path: Path) -> dict:
    obj=json.loads(path.read_text())
    if not isinstance(obj,dict): raise ValueError(f"object required: {path}")
    return obj


def _path(project: Path, value) -> Path:
    if not isinstance(value,str) or not value: raise ValueError("measured input path absent")
    return (project/ value).resolve()


def parse_process_limits(text: str) -> dict:
    """Read the foundry table's values AND width predicates, without defaults."""
    section=text.split('2.15 Maximum Current Densities',1)
    if len(section)!=2: raise ValueError('foundry current-density table absent')
    body=section[1].split('2.16 Layer Thickness',1)[0]
    rules=collections.defaultdict(list)
    pattern=re.compile(r'^[ \t]*(Metal[1-5]|TopMetal[12]|Contact|Via[1-4]|TopVia[12])[ \t]+([JI]MAX\w+)[ \t]+(mA(?:/µm|/Cnt|/Via)?)[ \t]+([\d.]+)[ \t]+A\.v[ \t]*([^\n]*)$',re.M)
    for m in pattern.finditer(body):
        layer,symbol,unit,value,predicate=m.groups()
        rule={'symbol':symbol,'unit':unit,'value':value,'source_row':m[0].strip()}
        if predicate.strip():
            numbers=re.findall(r'\d+(?:\.\d+)?',predicate)
            if '>' in predicate and len(numbers)==1:
                rule['width_gt_um']=numbers[0]
            elif '=' in predicate and len(numbers)==2:
                rule.update(width_min_um=numbers[0],width_max_um=numbers[1])
            else: raise ValueError('unsupported foundry width predicate: '+predicate)
        rules[layer.lower()].append(rule)
    if not rules: raise ValueError('foundry current-density rows unreadable')
    return dict(rules)


def parse_device_ratings(text: str) -> dict:
    """Body current-density ratings the PDK states in its own device sections.

    SG13G2 process spec 2.8 Rppd "Max. Current Density IMRPPD mA/um 1.2 11
    years @105C", 2.9 Rhigh IMRHIGH 0.6, and 2.7 Rsil "is limited by
    contacts". Keyed by the section's device name (the PDK's model name)."""
    ratings={};section=None
    def add(model, rating):
        ratings[model]=rating if model not in ratings else {}
    for line in text.splitlines():
        # Every section title ends the previous device's section; only a
        # one-word title (the device's model name) opens a rated section.
        if re.match(r'^\s*2\.\d+\s+\S',line):
            title=re.match(r'^\s*2\.\d+\s+([A-Za-z][\w-]*)\s*$',line)
            section=title.group(1).lower() if title else None;continue
        if not section:
            continue
        row=re.match(r'^\s*Max\.\s*Current Density\b(.*)$',line)
        if not row:
            continue
        if re.match(r'\s+is limited by contacts\b',row[1]):
            add(section,{'limited_by':'contacts','source_row':line.strip()})
            continue
        fields=re.fullmatch(r'\s+(IM\w+)\s+mA/[\u00b5\u03bc]m\s+(\d+(?:\.\d+)?)\s+(\d+)\s*years\s*@\s*(\d+)\s*°?C\s*',row[1])
        # Detect ambiguity even if the duplicate ends before the symbol.
        add(section,{'symbol':fields[1],'unit':'mA/\u00b5m','value':fields[2],'years':fields[3],
                     'temperature_c':fields[4],'source_row':line.strip()} if fields else {})
    return ratings


def rated_resistor_bodies(spice_text: str, ratings: dict, body_models=()) -> dict:
    """Count extracted resistor bodies identified by the selected models or PDK ratings."""
    found={}
    for line in __import__('_analog_a8_extraction_wrapper').logical_lines(spice_text):
        parts=line.split()
        if not parts or not parts[0].lower().startswith('x'):continue
        model=[p for p in parts if '=' not in p][-1].lower()
        if model in ratings or model in body_models:
            entry=found.setdefault(model,{'count':0,'rating':ratings.get(model,{})});entry['count']+=1
    return found


def resistor_body_currents(spice_text: str, ratings: dict, segment_currents: dict, groups: list, *,
                           transient: bool, saved: dict|None=None, body_models: dict|None=None) -> list:
    """Grade extracted resistor bodies against their PDK current ratings.

    The body's first two pins are its terminals. At a terminal node (with
    every node ideally shorted to it) the current the extracted wire segments
    deliver is the current entering the body (KCL); the same at the other
    terminal, negated, is the self-test. The graded current is the larger of
    the two magnitudes, the limit the PDK's per-um rating times the device's
    own width (x m). A terminal node that also joins another device, or an OP
    value that is absent, leaves the body NOT_MEASURED with that reason; in a
    transient every parasitic capacitor at the node carries current the
    segments do not show, so a capacitor there does too.

    `saved` = {instance: current} holds the body current the simulator itself
    saved for an instance (saved_body_vectors): an OP value in A, or the
    transient (window, first half, second half) statistics. A saved current is
    graded directly and takes the place of KCL: in an OP |I| against the
    limit; in a transient, as for wires, every peak within the limit is PASS,
    the average above it over the window and both halves is FAIL, anything
    else NOT_MEASURED (the PDK states no AC/peak body rule).
    """
    from _analog_a8_extraction_wrapper import logical_lines
    import analog_a7_post_layout_emit as a7
    body_models=body_models or {}
    group={node:tuple(g) for g in groups for node in g}
    lines=[l.split() for l in logical_lines(spice_text)]
    touching=collections.defaultdict(list)
    for parts in lines:
        if parts and parts[0].lower()=='.subckt':
            # a port also carries current from outside the extracted block
            for node in parts[2:]:touching[node.lower()].append('port '+node)
            continue
        if not parts or parts[0][0].lower() not in 'rcxvlibdeghfmq':continue
        if parts[0][0].lower()=='x':
            nodes=[p for p in parts[1:] if '=' not in p][:-1]
        else:
            nodes=parts[1:3]
        for node in nodes:touching[node.lower()].append(parts[0])
    results=[]
    instances=collections.Counter(parts[0].lower() for parts in lines if parts and parts[0][0].lower()=='x')
    for parts in lines:
        if not parts or not parts[0].lower().startswith('x'):continue
        tokens=[p for p in parts if '=' not in p];model=tokens[-1].lower()
        if model not in ratings and model not in body_models:continue
        rating=ratings.get(model) or {}
        if rating.get('limited_by')=='contacts':continue
        dimensions=[(k.lower(),v) for k,v in (p.split('=',1) for p in parts if '=' in p)
                    if k.lower() in ('w','m')]
        params=dict(dimensions)
        terminals=[node.lower() for node in tokens[1:3]]
        entry={'device':parts[0],'model':model,'terminals':terminals,'rule':rating}
        width=a7.spice_number(params.get('w',''))
        multiplier=a7.spice_number(params.get('m','1'))
        try:
            density=float(Fraction(rating['value']))
        except (KeyError,TypeError,ValueError,ZeroDivisionError,OverflowError):
            density=None
        detail=None
        if instances[parts[0].lower()]!=1 or len(tokens)<4:
            detail='extracted body instance is invalid or ambiguous'
        elif model in body_models and body_models[model] is None:
            detail='selected resistor model has no unique body element'
        elif density is None or not math.isfinite(density) or density<=0:
            detail='source resistor body current rating is absent or ambiguous'
        elif len(params)!=len(dimensions) or any(v is None or not math.isfinite(v) or v<=0
                                                for v in (width,multiplier)):
            detail='extracted body width or multiplicity is absent, invalid or ambiguous'
        else:
            limit=float(Fraction(rating['value'])*Fraction(str(width*1e6))*Fraction(str(multiplier))) \
                if math.isfinite(width*1e6*multiplier*density) else math.inf
            if not math.isfinite(limit) or limit<=0:
                detail='extracted body current limit is not finite and positive'
        if detail:
            results.append({**entry,'status':'NOT_MEASURED','detail':detail})
            continue
        instance=parts[0].lower()
        if instance in (saved or {}):
            native=saved[instance]
            if native is None or (not transient and not math.isfinite(native*1000)):
                results.append({**entry,'status':'NOT_MEASURED',
                                'detail':'simulator-saved body current is nonfinite or ambiguous'})
                continue
            entry.update(limit_mA=limit,width_um=width*1e6,m=multiplier,current_source='simulator-saved body current')
            if not transient:
                current=abs(native)*1000
                results.append({**entry,'status':'PASS' if current<=limit else 'FAIL','current_mA':current})
                continue
            whole,*halves=native
            averages=[abs(stats['avg'])*1000 for stats in (whole,*halves)]
            peak=whole['peak_abs']*1000
            status=('PASS' if peak<=limit else 'FAIL' if all(a>limit for a in averages) else 'NOT_MEASURED')
            results.append({**entry,'status':status,'current_mA':peak,'peak_mA':peak,
                            'average_mA':averages[0],'half_average_mA':averages[1:],
                            'current_statistics_a':whole,'current_statistics_halves_a':list(halves),
                            **({'detail':'peak exceeds the body rating and the average does not exceed it over '
                                         'the window and both halves; the PDK states no AC/peak body rule'}
                               if status=='NOT_MEASURED' else {})})
            continue
        reasons=[];currents=[]
        for node in terminals:
            members=group.get(node,(node,))
            others=sorted({e for m in members for e in touching[m]
                           if e!=parts[0] and (e.startswith('port ') or (e[0].lower()!='r'
                           and (transient or e[0].lower()!='c')))})
            if others:reasons.append(f'terminal {node} also joins {", ".join(others[:4])}')
            wires=[(nodes,value) for name,(nodes,value) in segment_currents.items()
                   if {n.lower() for n in nodes}&set(members)]
            if not wires:reasons.append(f'terminal {node} has no extracted wire segment')
            into=sum((value if nodes[1].lower() in members else 0.)-(value if nodes[0].lower() in members else 0.)
                     for nodes,value in wires)
            currents.append(into)
        if transient:reasons.append('transient body current not saved by the simulator, and parasitic capacitor '
                                    'currents are not in the capture for KCL')
        if reasons:
            results.append({**entry,'status':'NOT_MEASURED','detail':'; '.join(dict.fromkeys(reasons))})
            continue
        body=[currents[0],-currents[1]]
        current=max(abs(body[0]),abs(body[1]))*1000
        if not math.isfinite(current):
            results.append({**entry,'status':'NOT_MEASURED','detail':'body terminal current is nonfinite'})
            continue
        results.append({**entry,'status':'PASS' if current<=limit else 'FAIL','current_mA':current,
                        'limit_mA':limit,'width_um':width*1e6,'m':multiplier,
                        'terminal_currents_mA':[body[0]*1000,body[1]*1000],
                        'self_test_difference_mA':(body[0]-body[1])*1000})
    return results


# The body current a device model states itself, as an operating-point
# variable the simulator can save: CMC R3 (r3_cmc.va `OPM(ibody,"A","current
# through resistor body")`, the total of the instance's m).
BODY_CURRENT_VARIABLES={'r3_cmc':'ibody'}


def library_body_elements(post: Path, skip=()) -> dict:
    """Map selected resistor subcircuits to their native body-current element.

    Retain a model with ambiguous body elements as None so it stays in the
    inventory without generating a save card. Resolve relative includes from
    the including file and restrict .lib cards to their selected section.
    """
    from _analog_a8_extraction_wrapper import logical_lines
    skip={Path(p).resolve() for p in skip};seen=set();found={};definitions=collections.Counter()
    def read(path,section=None):
        path=Path(path).resolve()
        if (path,section) in seen or path in skip or not path.is_file():return
        seen.add((path,section));active=section is None;current=None;elements=[];models={}
        complete=True
        def finish(complete):
            body=[(e,models.get(m)) for e,m in elements if models.get(m) in BODY_CURRENT_VARIABLES]
            if body:
                found[current]=(body[0][0],body[0][1],BODY_CURRENT_VARIABLES[body[0][1]]) \
                    if complete and len(body)==1 else None
        for line in logical_lines(path.read_text(errors='replace')):
            t=line.split();low=[x.lower().strip('\'"') for x in t]
            if not t or t[0][0] in '*;':continue
            if low[0]=='.lib' and len(t)==2:
                if section is not None:active=low[1]==section
                continue
            if low[0]=='.endl':
                if section is not None:active=False
                continue
            if not active:continue
            if low[0]=='.lib' and len(t)>=3:read(path.parent/t[1].strip('\'"'),low[2]);continue
            if low[0] in ('.include','.inc'):
                source=path.parent/t[1].strip('\'"') if len(t)>=2 and low[1] else None
                if source is not None and source.is_file():
                    read(source)
                elif current:
                    complete=False
                continue
            if low[0]=='.subckt' and len(t)>=2:
                if current:finish(False)
                current=low[1];definitions[current]+=1;elements=[];models={};complete=True;continue
            if low[0]=='.model' and len(t)>=3:models[low[1]]=low[2];continue
            if low[0]=='.ends' and current:
                finish(complete and (len(t)==1 or low[1]==current))
                current=None;continue
            if current and low[0][0] not in '.+':
                tokens=[x for x in low if '=' not in x]
                if len(tokens)>=3:elements.append((low[0],tokens[-1]))
        if current:finish(False)
    for line in logical_lines(Path(post).read_text()):
        t=line.split()
        if len(t)>=2 and t[0].lower()=='.lib':read(Path(post).parent/t[1].strip('\'"'),t[2].lower() if len(t)>2 else None)
        elif len(t)>=2 and t[0].lower() in ('.include','.inc'):read(Path(post).parent/t[1].strip('\'"'))
    # Multiple reachable definitions cannot identify one executed body.
    return {name:body if definitions[name]==1 else None for name,body in found.items()}


def saved_body_vectors(spice_text: str, prefix: str, elements: dict) -> dict:
    """{extracted instance: (save card, native vector)} for each instance of a
    subcircuit with a body element; `prefix` is the instance hierarchy down to
    the extracted subcircuit (ngspice names a flattened element by its letter,
    then the full instance path)."""
    from _analog_a8_extraction_wrapper import logical_lines
    vectors={}
    for line in logical_lines(spice_text):
        parts=line.split()
        if not parts or not parts[0].lower().startswith('x'):continue
        model=[p for p in parts if '=' not in p][-1].lower()
        body=elements.get(model)
        if body is None:continue
        element,_,variable=body
        name=f"@{element[0]}.{prefix}{parts[0].lower()}.{element}[{variable}]"
        vectors[parts[0].lower()]=(f'.save {name}',f'i({name})')
    return vectors


def process_rating_context(text: str) -> dict:
    """Retain the table's stated rating, without deriving a derating law."""
    body=text.split('2.15 Maximum Current Densities',1)[-1].split('2.16 Layer Thickness',1)[0]
    found=re.search(r'\(\s*([\d.]+)\s*years\s*@\s*([+-]?[\d.]+)\s*°?C\s*\)',body)
    if not found:return {}
    return {'duration_years':float(found[1]),'temperature_c':float(found[2]),
            'source_section':'2.15 Maximum Current Densities','source_text':found[0]}


def native_rating_context(transcript: str, rating: dict|None, binding: dict) -> dict:
    values={float(v) for v in re.findall(r'(?i)Doing analysis at TEMP\s*=\s*([+-]?[\d.]+(?:e[+-]?\d+)?)',transcript)}
    temperature=next(iter(values)) if len(values)==1 else None
    declared=(binding.get('conditions') or {}).get('temperature_c')
    if temperature is not None and declared is not None and temperature!=float(declared):
        raise ValueError('native temperature differs from source-bound conditions')
    matched=bool(rating) and temperature is not None and temperature==rating.get('temperature_c')
    if not rating:
        qualification_detail='source current-density rating is absent'
    elif temperature is None:
        qualification_detail='native analysis temperature is absent'
    elif not matched:
        qualification_detail='native analysis temperature differs from the source current-density rating'
    else:
        qualification_detail='native analysis temperature exactly matches the source current-density rating'
    return {'source_rating':rating or {},'native_temperature_c':temperature,
            'temperature_matches_source_rating':matched,
            'qualification_status':'PASS' if matched else 'NOT_MEASURED',
            'qualification_detail':qualification_detail,
            'comparison_scope':'source-rated native temperature' if matched else 'numeric current comparison only',
            'lifetime_scope':'foundry table rating only; no temperature/lifetime extrapolation'}


def resistor_aliases(header: dict, rows: list[dict]):
    """Bind exact zero aliases only under the corrected native reader header."""
    declared='reader_resistance_offset_ohm' in header or 'zero_resistance' in header
    corrected=(header.get('reader_resistance_offset_ohm')==0 and
               header.get('zero_resistance')=='ideal-equivalence')
    if declared and not corrected:raise ValueError('unsupported native resistor reader semantics')
    parent={}
    def root(node):
        node=node.lower();parent.setdefault(node,node)
        while parent[node]!=node:
            parent[node]=parent[parent[node]];node=parent[node]
        return node
    ideals=[]
    if corrected:
        for row in rows:
            ideal=row.get('ideal_short')
            if not isinstance(ideal,bool) or ideal!=(row['resistance_ohm']==0):
                raise ValueError('ideal alias differs from exact native resistance')
            if ideal:
                if row['ext_resistance_value']!=0:raise ValueError('ideal alias EXT value is not zero')
                a,b=root(row['node_a']),root(row['node_b']);parent[b]=a;ideals.append(row)
    def same(a,b):return root(a)==root(b)
    groups=collections.defaultdict(list)
    for node in list(parent):groups[root(node)].append(node)
    return corrected,ideals,same,[sorted(group) for group in groups.values()]


def bind_native_resistors(header: dict, rows: list[dict], spice_text: str) -> list:
    """Match actual emitted positive R cards to native geometry and aliases.

    Collectors may use this same binding before resolving each card's actual
    native voltage vectors. Ideal rows have no resistor/current entry.
    """
    import _analog_a8_extraction_wrapper as wrapper
    corrected,_,_,groups=resistor_aliases(header,rows)
    labels={node:group[0] for group in groups for node in group}
    endpoints=lambda nodes:tuple(sorted(labels.get(n.lower(),n.lower()) for n in nodes))
    bucket=collections.defaultdict(list)
    for row in rows:
        if corrected and row['ideal_short']:continue
        mohms=struct.unpack('f',struct.pack('f',(0 if corrected else .5)+header['resist_scale']*row['ext_resistance_value']))[0]
        resistance=float(format(mohms/1000,'.6g'))
        bucket[(endpoints([row['node_a'],row['node_b']]),resistance)].append(row)
    result=[];names=set()
    for line in wrapper.logical_lines(spice_text):
        parts=line.split()
        if not parts or parts[0][0].lower()!='r' or len(parts)!=4:continue
        if parts[0].lower() in names:raise ValueError('duplicate native resistor identity')
        names.add(parts[0].lower());resistance=float(parts[3])
        key=(endpoints(parts[1:3]),resistance)
        if not math.isfinite(resistance) or resistance<=0 or not bucket[key]:
            raise ValueError('native resistor differs from emitted EXT geometry/ideal aliases')
        result.append((parts,bucket[key].pop(),resistance))
    if any(bucket.values()):raise ValueError('native positive resistor/geometry multiplicity differs')
    return result


def material_map(technology: str) -> tuple[dict,set]:
    """Bind native types through the actual tech's aliases, LEF and contacts."""
    import analog_a5_pdk_device_limits as pdk
    identity=pdk.layer_identity(technology)
    # Magic also accepts unindented LEF bodies (the installed IHP source
    # uses them). Section boundaries, rather than indentation, own this map.
    lef=[];inside=False
    for raw in technology.splitlines():
        line=raw.split('#',1)[0].strip()
        if line=='lef':inside=True;continue
        if line=='end':inside=False;continue
        if inside and line:lef.append(line)
    mapped={}
    for line in lef:
        parts=line.split()
        if len(parts)<3 or parts[0] not in ('routing','cut'): continue
        canonical=identity.canon.get(parts[1])
        if canonical: mapped[canonical]=parts[2].lower()
    # The foundry Contact row applies to actual device/poly-to-Metal1
    # contacts. Higher-level capacitor contacts are not guessed to be these.
    for canonical,residues in identity.connects.items():
        targets=[mapped.get(r) for r in residues]
        if canonical not in mapped and targets.count('metal1')==1 and sum(t is not None for t in targets)==1:
            mapped[canonical]='contact'
    aliases={alias:mapped[canonical] for alias,canonical in identity.canon.items() if canonical in mapped}
    return aliases,set(identity.canon)


def _native_header(stream):
    """Bound metadata and individual lines, not the sum of declared vector names."""
    limit = 4 * 1024 * 1024
    metadata = 0
    count = remaining = None
    while True:
        try:
            line = stream.readline(limit + 1)
        except EOFError as exc:
            raise ValueError('compressed native raw stream truncated') from exc
        if not line or len(line) > limit:
            raise ValueError('native raw header incomplete')
        text = line.decode('utf-8').strip()
        if remaining is None or not text:
            metadata += len(line)
            if metadata > limit:
                raise ValueError('native raw header incomplete')
        if text in ('Binary:', 'Values:'):
            if remaining != 0:
                raise ValueError('native raw variable indices differ')
            yield text
            return
        if remaining is not None:
            if text:
                fields = text.split(None, 2)
                if (not remaining or len(fields) < 2 or not fields[0].isdigit()
                        or int(fields[0]) != count - remaining):
                    raise ValueError('native raw variable indices differ')
                remaining -= 1
        elif text.startswith('No. Variables:') and count is None:
            count = int(text.split(':', 1)[1])
        elif text == 'Variables:':
            if count is None or count < 1:
                raise ValueError('native raw dimensions absent')
            remaining = count
        if text:
            yield text


class NativeRaw:
    def __init__(self, path, *, optional_vectors=()):
        self.path=Path(path)
        compressed=self.path.suffix=='.gz'
        with (gzip.open(self.path,'rb') if compressed else self.path.open('rb')) as stream:
            header = list(_native_header(stream))
            offset, mode = stream.tell(), header[-1]
            if compressed:
                if mode!='Binary:':raise ValueError('compressed native raw must have a binary payload')
                def dimension(key):
                    value=next((l.split(':',1)[1].strip() for l in header if l.startswith(key+':')),None)
                    if value is None or not value.isdigit() or int(value)<1:raise ValueError('native raw dimensions absent')
                    return int(value)
                expected=dimension('No. Points')*dimension('No. Variables')*8
                payload=bytearray()
                while len(payload)<=expected:
                    try:part=stream.read(min(1024*1024,expected+1-len(payload)))
                    except EOFError as exc:raise ValueError('compressed native raw stream truncated') from exc
                    if not part:break
                    payload.extend(part)
                if len(payload)!=expected:raise ValueError('native raw payload dimensions differ')
        self.plot=next((l.split(':',1)[1].strip() for l in header if l.startswith('Plotname:')),'')
        flags=next((l.split(':',1)[1].split() for l in header if l.startswith('Flags:')),[])
        if 'real' not in flags or 'complex' in flags:raise ValueError('real native capture required')
        def count(key):
            value=next((l.split(':',1)[1].strip() for l in header if l.startswith(key+':')),None)
            if value is None or not value.isdigit() or int(value)<1:raise ValueError('native raw dimensions absent')
            return int(value)
        n,m=count('No. Points'),count('No. Variables')
        begin=header.index('Variables:')
        self.names=[re.sub(r'^v\((.*)\)$',r'\1',line.split()[1].lower()) for line in header[begin+1:-1]]
        if len(self.names)!=m:raise ValueError('native raw variable indices differ')
        self.optional_vectors=set(optional_vectors)
        self.index,self.ambiguous_vectors=_capture_columns(self.names,self.optional_vectors)
        self.optional_columns=[i for i,name in enumerate(self.names) if name in self.optional_vectors]
        if mode=='Binary:':
            if compressed:
                self.values=np.frombuffer(memoryview(payload).toreadonly(),dtype='<f8').reshape(n,m)
            else:
                if self.path.stat().st_size-offset!=n*m*8:raise ValueError('native raw payload dimensions differ')
                self.values=np.memmap(self.path,mode='r',dtype='<f8',offset=offset,shape=(n,m))
        else:
            with self.path.open() as stream:
                stream.seek(offset);lines=[l.split() for l in stream if l.strip()]
            if len(lines)!=n*m:raise ValueError('native ASCII payload dimensions differ')
            values=[]
            for point in range(n):
                if len(lines[point*m])!=2 or int(lines[point*m][0])!=point:
                    raise ValueError('native ASCII point index differs')
                values.extend(float(l[-1]) for l in lines[point*m:(point+1)*m])
            self.values=np.array(values).reshape(n,m)
        self.shape=(n,m)


    def row(self, index=0):
        values=self.values[index]
        if not self.finite_rows(values):raise ValueError('nonfinite native waveform value')
        return {**{name:float(values[i]) for name,i in self.index.items()},
                **dict.fromkeys(self.ambiguous_vectors,math.nan),'0':0.0}

    def finite_rows(self, values):
        finite=np.isfinite(values)
        finite[...,self.optional_columns]=True
        return np.all(finite,axis=-1)

    def take(self, values, names):
        columns=[self.index[name.lower()] if name!='0' else 0 for name in names]
        out=np.array(values[:,columns],copy=True)
        for i,name in enumerate(names):
            if name=='0':out[:,i]=0
        return out

    def segments(self, window, chunk=32):
        if self.plot!='Transient Analysis' or not self.names or self.names[0]!='time':
            raise ValueError('native transient time capture required')
        start,stop=window
        if not all(math.isfinite(v) for v in window) or not 0<=start<stop:
            raise ValueError('finite nonempty measurement window required')
        times=self.values[:,0]
        if not np.all(np.isfinite(times)) or np.any(np.diff(times)<=0):
            raise ValueError('native time grid is nonfinite or not strictly increasing')
        if times[0]>start or times[-1]<stop:raise ValueError('native capture does not cover measurement window')
        first=max(0,int(np.searchsorted(times,start))-1)
        last=min(len(times)-1,int(np.searchsorted(times,stop)))
        for index in range(first,last,chunk):
            end=min(last,index+chunk)
            t0=np.asarray(times[index:end]);t1=np.asarray(times[index+1:end+1])
            a=np.maximum(t0,start);b=np.minimum(t1,stop);keep=b>a
            x=np.asarray(self.values[index:end])[keep];y=np.asarray(self.values[index+1:end+1])[keep]
            if not np.all(self.finite_rows(x)) or not np.all(self.finite_rows(y)):
                raise ValueError('nonfinite native waveform value')
            yield b[keep]-a[keep],x,y,((a-t0)/(t1-t0))[keep],((b-t0)/(t1-t0))[keep]


def window_statistics(raw: NativeRaw, window, expressions, *, chunk=32):
    """Piecewise-linear integrals, never averages of adaptive sample points.

    Each expression is (positive-vector, negative-vector, divisor). Native
    resistor current is the two actual voltages divided by its emitted R.
    """
    return window_statistics_many(raw,[window],expressions,chunk=chunk)[0]


def window_statistics_many(raw: NativeRaw, windows, expressions, *, chunk=32, block=4096):
    """window_statistics for several windows in one sequential read.

    Bit-for-bit the per-window result: each window keeps its own 32-segment
    chunks and accumulation order; only the per-sample expression values
    (positive - negative) / divisor are computed once per sample and shared by
    every window and by both ends of each segment, and the capture is read
    once, in order, in blocks of samples.
    """
    left=[e[0] for e in expressions];right=[e[1] for e in expressions]
    divisor=np.array([e[2] for e in expressions],dtype=float)
    if np.any(~np.isfinite(divisor)) or np.any(divisor==0):raise ValueError('finite nonzero expression divisor required')
    if raw.plot!='Transient Analysis' or not raw.names or raw.names[0]!='time':
        raise ValueError('native transient time capture required')
    times=np.asarray(raw.values[:,0])
    if not np.all(np.isfinite(times)) or np.any(np.diff(times)<=0):
        raise ValueError('native time grid is nonfinite or not strictly increasing')
    count=len(expressions);plans=[];states=[]
    for window in windows:
        start,stop=window
        if not all(math.isfinite(v) for v in window) or not 0<=start<stop:
            raise ValueError('finite nonempty measurement window required')
        if times[0]>start or times[-1]<stop:raise ValueError('native capture does not cover measurement window')
        first=max(0,int(np.searchsorted(times,start))-1)
        last=min(len(times)-1,int(np.searchsorted(times,stop)))
        plans.extend((index,len(states),min(last,index+chunk)) for index in range(first,last,chunk))
        states.append({'window':(start,stop),'integral':np.zeros(count),'absolute':np.zeros(count),
                       'square':np.zeros(count),'low':np.full(count,np.inf),'high':np.full(count,-np.inf),
                       'duration':0.})
    plans.sort()
    columns_left=[raw.index[n.lower()] if n!='0' else 0 for n in left]
    columns_right=[raw.index[n.lower()] if n!='0' else 0 for n in right]
    zero_left=[i for i,n in enumerate(left) if n=='0'];zero_right=[i for i,n in enumerate(right) if n=='0']
    optional=np.array([a.lower() in raw.optional_vectors and b=='0' for a,b in zip(left,right)],dtype=bool)
    has_optional=optional.any()
    cache=[0,0,None,None]  # rows [lo, hi), expression values, row finiteness
    def rows(lo,hi):
        if cache[2] is None or lo<cache[0] or hi>cache[1]:
            top=min(len(times),max(hi,lo+block))
            data=np.asarray(raw.values[lo:top])
            a=np.array(data[:,columns_left],copy=True);b=np.array(data[:,columns_right],copy=True)
            if zero_left:a[:,zero_left]=0
            if zero_right:b[:,zero_right]=0
            if has_optional:
                values=a[:,optional]
                a[:,optional]=np.where(np.isfinite(values),values,np.nan)
            cache[:]=[lo,top,(a-b)/divisor,raw.finite_rows(data)]
        return cache[2][lo-cache[0]:hi-cache[0]],cache[3][lo-cache[0]:hi-cache[0]]
    for index,which,end in plans:
        state=states[which];start,stop=state['window']
        t0=times[index:end];t1=times[index+1:end+1]
        a=np.maximum(t0,start);b=np.minimum(t1,stop);keep=b>a
        values,finite=rows(index,end+1)
        if not np.all(finite[:-1][keep]) or not np.all(finite[1:][keep]):
            raise ValueError('nonfinite native waveform value')
        # The same column-major layout the per-chunk gather had: numpy's
        # axis-0 sums below then add in the same order, bit for bit.
        v0=np.asfortranarray(values[:-1][keep]);v1=np.asfortranarray(values[1:][keep])
        dt=(b[keep]-a[keep]);fa=((a-t0)/(t1-t0))[keep];fb=((b-t0)/(t1-t0))[keep]
        delta=v1-v0;u=v0+fa[:,None]*delta;v=v0+fb[:,None]*delta;weight=dt[:,None]
        state['integral']+=np.sum(weight*(u+v)/2,axis=0)
        state['square']+=np.sum(weight*(u*u+u*v+v*v)/3,axis=0)
        # Integrate |I| exactly across a linear segment's zero crossing.
        aa,bb=np.abs(u),np.abs(v);cross=u*v<0
        area=(aa+bb)/2
        np.divide(aa*aa+bb*bb,2*(aa+bb),out=area,where=cross)
        state['absolute']+=np.sum(weight*area,axis=0)
        state['low']=np.minimum(state['low'],np.minimum(u,v).min(axis=0))
        state['high']=np.maximum(state['high'],np.maximum(u,v).max(axis=0))
        state['duration']+=float(np.sum(dt))
    results=[]
    for state in states:
        start,stop=state['window'];total=stop-start
        integral,absolute,square,low,high=(state[k] for k in ('integral','absolute','square','low','high'))
        if not math.isclose(state['duration'],total,rel_tol=1e-12,abs_tol=0):raise ValueError('native waveform window has gaps')
        finite=np.logical_and.reduce([np.isfinite(value) for value in (integral,absolute,square,low,high)])
        if np.any(~finite & ~optional):
            raise ValueError('nonfinite integrated native quantity')
        results.append([{'avg':float(integral[i]/total),'abs_avg':float(absolute[i]/total),
                         'rms':float(np.sqrt(square[i]/total)),'min':float(low[i]),'max':float(high[i]),
                         'peak_abs':float(max(abs(low[i]),abs(high[i])))} if finite[i] else None for i in range(count)])
    return results


def product_statistics(raw: NativeRaw, window, left, right):
    """Integrate a product of two measured piecewise-linear quantities."""
    total=window[1]-window[0];integral=0.;low=math.inf;high=-math.inf
    for dt,x,y,a,b in raw.segments(window):
        endpoints=[]
        for first,second,divisor in (left,right):
            if not math.isfinite(divisor) or divisor==0:raise ValueError('invalid product divisor')
            u=(raw.take(x,[first])-raw.take(x,[second]))[:,0]/divisor
            v=(raw.take(y,[first])-raw.take(y,[second]))[:,0]/divisor
            endpoints.append((u+a*(v-u),u+b*(v-u)))
        u0,u1=endpoints[0];v0,v1=endpoints[1]
        du,dv=u1-u0,v1-v0;c0=u0*v0;c1=u0*dv+v0*du;c2=du*dv
        integral+=float(np.sum(dt*(c0+c1/2+c2/3)))
        ends=c0+c1+c2;lo=np.minimum(c0,ends);hi=np.maximum(c0,ends)
        vertex=np.zeros_like(c0);np.divide(-c1,2*c2,out=vertex,where=c2!=0)
        inside=(c2!=0)&(vertex>0)&(vertex<1)
        value=c0+c1*vertex+c2*vertex*vertex
        lo=np.where(inside,np.minimum(lo,value),lo);hi=np.where(inside,np.maximum(hi,value),hi)
        low=min(low,float(lo.min()));high=max(high,float(hi.max()))
    if not all(math.isfinite(value) for value in (integral,low,high)):
        raise ValueError('nonfinite integrated native product')
    return {'avg':integral/total,'min':low,'max':high,'peak_abs':max(abs(low),abs(high))}


def native_capture(record, *, transient):
    """Locate the native capture and its optional compressed storage path."""
    outputs=record.get('outputs') or {};name='tran.raw' if transient else 'op.raw'
    metadata=record.get('native_raw')
    if metadata is None:
        selected=[Path(p) for p in outputs if p.endswith('/'+name)]
        if len(selected)!=1:raise ValueError('native capture absent or ambiguous')
        return selected[0]
    required={'executed_path', 'stored_path', 'encoding'}
    if not isinstance(metadata,dict) or not required<=set(metadata) or metadata['encoding']!='gzip':
        raise ValueError('native raw storage metadata incomplete')
    executed,stored=Path(metadata['executed_path']),Path(metadata['stored_path'])
    if (executed.name != name or stored.name != name + '.gz' or os.path.abspath(executed.parent) != os.path.abspath(stored.parent)):
        raise ValueError('stored native raw is not its declared output')
    if any(p.endswith('/'+name) for p in outputs):
        raise ValueError('native raw storage outputs are ambiguous')
    return stored


def _capture_columns(names, optional):
    duplicates={name for name,count in collections.Counter(names).items() if count>1}
    if duplicates-optional:raise ValueError('duplicate native raw vectors')
    return {name:i for i,name in enumerate(names) if name not in duplicates},duplicates


def read_op_capture(path: Path, *, optional_vectors=()) -> dict:
    if path.suffix=='.gz':
        raw=NativeRaw(path,optional_vectors=optional_vectors)
        if raw.plot!='Operating Point' or raw.shape[0]!=1:
            raise ValueError('native OP capture must contain one point')
        return raw.row()
    with path.open('rb') as src:
        binary = any(line == 'Binary:' for line in _native_header(src))
    if binary:
        raw=NativeRaw(path,optional_vectors=optional_vectors)
        if raw.plot!='Operating Point' or raw.shape[0]!=1:
            raise ValueError('native OP capture must contain one point')
        return raw.row()
    lines=path.read_text().splitlines()
    if not any(re.match(r'(?i)^Plotname:\s*Operating Point\s*$',x) for x in lines):
        raise ValueError('native capture is not an operating point')
    if not any(re.match(r'^No\. Points:\s*1\s*$',x) for x in lines):
        raise ValueError('native OP capture must contain one point')
    a,b=lines.index('Variables:'),lines.index('Values:')
    names=[re.sub(r'^v\((.*)\)$',r'\1',line.split()[1].lower()) for line in lines[a+1:b] if line.strip()]
    values=[float(line.split()[-1]) for line in lines[b+1:] if line.strip()]
    optional=set(optional_vectors)
    index,duplicates=_capture_columns(names,optional)
    if len(names)!=len(values) or any(not math.isfinite(v) for name,v in zip(names,values) if name not in optional):
        raise ValueError('native OP values missing/nonfinite')
    out={name:values[i] for name,i in index.items()}
    out.update(dict.fromkeys(duplicates,math.nan))
    out['0']=0.0
    return out


def supply_wave_statistics(capture,window,deck: str,supplies: dict,external: dict) -> dict:
    """Measure explicitly selected native voltage-source branches and I*V."""
    from _analog_a8_extraction_wrapper import logical_lines
    if not isinstance(supplies,dict):raise ValueError('supply selections must map rails to native voltage sources')
    cards=[line.split() for line in logical_lines(deck)]
    result={}
    for net,identity in supplies.items():
        if not isinstance(identity,str) or not identity:raise ValueError('native supply source name required')
        sources=[card for card in cards if card and card[0].lower()==identity.lower()
                 and card[0].lower().startswith('v')]
        if len(sources)!=1 or len(sources[0])<4:raise ValueError('declared native supply source is absent/ambiguous')
        name,positive,negative=sources[0][:3]
        if positive.lower()!=external.get(net.lower(),net.lower()):
            raise ValueError('native supply source does not feed its declared rail')
        vectors=[v for v in (f'i({name.lower()})',name.lower()+'#branch') if v in capture.index]
        if len(vectors)!=1:raise ValueError('native supply branch current is absent/ambiguous')
        voltage=(positive.lower(),negative.lower(),1);current=(vectors[0],'0',-1)
        result[net]={'source':name,'positive_node':positive,'negative_node':negative,
            'current_vector':vectors[0],'current_a':window_statistics(capture,window,[current])[0],
            'voltage_v':window_statistics(capture,window,[voltage])[0],
            'power_w':product_statistics(capture,window,voltage,current),'window_s':window}
    return result


TIME_FUNCTION=re.compile(r'(?i)\b(pwl|pulse|sin|exp|sffm|am|trrandom|trnoise)\s*\(([^)]*)\)')
_SOURCE_LINE=re.compile(r'(?i)^([vi]\S*)\s+(\S+)\s+(\S+)\s+(.*)$')
_SUFFIX=(('meg',Fraction(10**6)),('mil',Fraction(254,10**7)),('t',Fraction(10**12)),('g',Fraction(10**9)),
         ('k',Fraction(1000)),('m',Fraction(1,1000)),('u',Fraction(1,10**6)),('n',Fraction(1,10**9)),
         ('p',Fraction(1,10**12)),('f',Fraction(1,10**15)),('a',Fraction(1,10**18)))


def exact_number(token: str) -> Fraction:
    """A SPICE number as an exact fraction (`1000n` -> 1/1000000)."""
    m=re.match(r'^([-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?)([a-z]*)$',token.strip().strip('\'"'),re.I)
    if not m:raise ValueError(f'not a SPICE number: {token}')
    suffix=m.group(2).lower()
    return Fraction(m.group(1))*next((k for s,k in _SUFFIX if suffix.startswith(s)),Fraction(1))


def deck_sources(text: str) -> list:
    """Top-level independent V/I sources: (name, function or None, argument tokens, value text)."""
    from _analog_a8_extraction_wrapper import logical_lines
    found=[];depth=0;control=False
    for line in logical_lines(text):
        s=line.strip()
        if re.match(r'(?i)^\.control\b',s):control=True
        if control:
            control=not re.match(r'(?i)^\.endc\b',s);continue
        if re.match(r'(?i)^\.subckt\b',s):depth+=1
        elif re.match(r'(?i)^\.ends\b',s):depth-=1
        m=_SOURCE_LINE.match(s)
        if depth or not m:continue
        f=TIME_FUNCTION.search(m.group(4))
        found.append((m.group(1),f.group(1).lower() if f else None,
                      [a for a in re.split(r'[\s,]+',f.group(2).strip()) if a] if f else [],m.group(4)))
    return found


def deck_tran(text: str):
    """(step, stop or None) exact, from the deck's first .tran (or .control tran) line."""
    from _analog_a8_extraction_wrapper import logical_lines
    for line in logical_lines(text):
        parts=line.split()
        if parts and parts[0].lower() in ('.tran','tran') and len(parts)>=2:
            return exact_number(parts[1]),(exact_number(parts[2]) if len(parts)>=3 else None)
    return None


def workload_frame(deck_text: str, clock_source: str|None=None) -> dict:
    """Ramp end, running PULSE sources, their common period and the clock."""
    sources=deck_sources(deck_text);ramps=[];pulses=[]
    for name,function,args,_ in sources:
        if function=='pwl' and len(args)>=4:
            pairs=[(exact_number(args[i]),exact_number(args[i+1])) for i in range(0,len(args)-1,2)]
            ramps.append(next((t for t,v in pairs[1:] if v!=0),Fraction(0)) if pairs[0][1]==0 else Fraction(0))
        if function=='pulse' and len(args)>=7 and exact_number(args[0])!=exact_number(args[1]):
            pulses.append({'source':name,'start':exact_number(args[2]),'period':exact_number(args[6])})
    if any(q['period']<=0 for q in pulses):raise ValueError('PULSE source without a positive period')
    common=None
    if pulses:
        d=math.lcm(*[q['period'].denominator for q in pulses])
        common=Fraction(math.lcm(*[int(q['period']*d) for q in pulses]),d)
    clocks=[q for q in pulses if clock_source is None or q['source'].lower()==clock_source.lower()]
    return {'sources':sources,'ramp':max(ramps,default=Fraction(0)),'pulses':pulses,'common':common,
            'begin':max([max(ramps,default=Fraction(0)),*[q['start'] for q in pulses]]),
            'clock':clocks[0] if len(clocks)==1 else None}


def declared_line(project: Path, source: str, needle: str) -> str:
    """The text of a declared `path:line` inside the project; it must state `needle`."""
    if not isinstance(source,str) or ':' not in source:raise ValueError(f'declared source is not path:line: {source!r}')
    path,line=source.rsplit(':',1)
    target=(Path(project)/path).resolve()
    if not line.isdigit() or not target.is_file() or Path(project).resolve() not in target.parents:
        raise ValueError(f'declared source does not exist in the project: {source}')
    lines=target.read_text(errors='replace').splitlines()
    if not 1<=int(line)<=len(lines):raise ValueError(f'declared source line does not exist: {source}')
    text=lines[int(line)-1]
    if not re.search(r'(?<![\w.])'+re.escape(str(needle))+r'(?![\w])',text):
        raise ValueError(f'declared source {source} does not state {needle}')
    return text


def reset_slot_starts(times, values, active: str, begin: float, stop: float) -> list:
    """Start times of the declared reset's active slots in [begin, stop].

    The logic level is the midpoint of the node's own measured swing there;
    a slot already active at `begin` is a start-up partial and is skipped.
    Each start is the linear crossing of that midpoint between two samples."""
    import numpy as np
    t=np.asarray(times,dtype=float);v=np.asarray(values,dtype=float)
    keep=(t>=begin)&(t<=stop);t,v=t[keep],v[keep]
    if len(t)<2 or not np.all(np.isfinite(v)) or v.max()==v.min():return []
    mid=(v.max()+v.min())/2
    on=v<mid if active=='low' else v>mid
    starts=[]
    for i in np.nonzero(~on[:-1]&on[1:])[0]:
        starts.append(float(t[i]+(mid-v[i])/(v[i+1]-v[i])*(t[i+1]-t[i])))
    return starts


def transient_workload(deck_text: str, bench_text: str|None=None, workload: dict|None=None, *,
                       project: Path|None=None, reset_trace=None) -> dict:
    """The graded window and whether it covers the workload, from decks and
    the declared case only (convention flow/rtl_conventions.json#analog_em_workload_window).

    The periodic window starts once the power-on ramp is over and every running
    PULSE has started, and spans the largest whole number of their common period
    before the executed stop. It covers the workload when every running PULSE
    fits, no source still changes after it (PWL change or repeat, SIN/EXP/...),
    and the run reaches the bench's own declared stop.
    Conversion rule (both declared, each `source` = project path:line stating
    it): workload = {periods, source, reset: {node, active: low|high, source}},
    applicable only when every source other than the one running clock is
    held DC after the ramp. Then the window is one complete conversion as the
    DUT's own reset defines it: from the first reset-slot start after `begin`
    to the next one (reset_trace = (times, values) of the reset node from the
    native capture). No such pair in the run -> not covered.
    """
    workload=workload or {}
    frame=workload_frame(deck_text,(workload.get('clock_source')))
    executed=deck_tran(deck_text)
    if executed is None or executed[1] is None:raise ValueError('executed deck has no transient analysis')
    stop=executed[1];begin=frame['begin'];common=frame['common']
    if stop<=begin:raise ValueError('workload ends before the power-on ramp and every periodic source have started')
    whole=math.floor((stop-begin)/common) if common else None
    end=begin+whole*common if whole else stop
    reasons=[];held=[]
    clock=frame['clock']
    for name,function,args,value in frame['sources']:
        if clock and name==clock['source']:continue
        if function in ('sin','exp','sffm','am','trrandom','trnoise'):
            reasons.append(f'{name}: {function} source');held.append({'source':name,'held':False})
        elif function=='pulse':
            held.append({'source':name,'held':exact_number(args[0])==exact_number(args[1]),
                         'value':float(exact_number(args[0]))})
        elif function=='pwl':
            if re.search(r'(?i)\br\s*=',value):reasons.append(f'{name}: repeating PWL')
            pairs=[(exact_number(args[i]),exact_number(args[i+1])) for i in range(0,len(args)-1,2)]
            before=[v for t_,v in pairs if t_<=end]
            at_end=before[-1] if before else pairs[0][1]
            moving=any(t_>end and v!=at_end for t_,v in pairs)
            if moving:reasons.append(f'{name}: PWL still changing after the window end')
            late=any(t_>=frame['ramp'] and v!=pairs[-1][1] for t_,v in pairs) or bool(re.search(r'(?i)\br\s*=',value))
            held.append({'source':name,'held':not late and not moving,'value':float(pairs[-1][1])})
        else:
            number=re.sub(r'(?i)^dc\s+','',value.strip()).split()
            try:held.append({'source':name,'held':True,'value':float(exact_number(number[0]))})
            except (ValueError,IndexError):held.append({'source':name,'held':False})
    if whole is not None and whole<1:reasons.insert(0,'window shorter than one common period of the running PULSE sources')
    bench=deck_tran(bench_text) if bench_text else None
    reaches=bench is not None and bench[1] is not None and stop>=bench[1]
    conversion=None
    count,origin,reset=workload.get('periods'),workload.get('source'),workload.get('reset')
    if count is not None or reset is not None:
        if isinstance(count,bool) or not isinstance(count,int) or count<1:
            raise ValueError('declared workload periods must be a positive integer')
        if not isinstance(reset,dict) or reset.get('active') not in ('low','high') or not reset.get('node'):
            raise ValueError('declared workload needs its reset: {node, active: low|high, source}')
        if project is None:raise ValueError('declared workload sources need the project to resolve them')
        declared_line(project,origin,count);declared_line(project,reset.get('source'),reset['node'])
        if clock is None:raise ValueError('declared conversion needs exactly one running PULSE clock (or clock_source)')
        conversion={'periods':count,'source':origin,'reset':reset,
                    'inputs_held_dc':all(h['held'] for h in held)}
        if not conversion['inputs_held_dc']:
            conversion['applies']=False
        else:
            conversion['applies']=True
            starts=reset_slot_starts(*reset_trace,reset['active'],float(begin),float(stop)) if reset_trace else []
            conversion['reset_slot_starts_s']=starts[:4]
            if len(starts)>=2:
                measured=(Fraction(starts[1])-Fraction(starts[0]))/clock['period']
                conversion['measured_conversion_periods']=float(measured)
                # R9: the reset must repeat at the declared conversion length
                # (whole clock periods); another spacing (a faster reset, a
                # glitch on the node) is not the declared conversion.
                conversion['reset_spacing_matches_declared']=round(measured)==count
                if conversion['reset_spacing_matches_declared']:
                    begin,end=Fraction(starts[0]),Fraction(starts[1])
                    reasons=[r for r in reasons if not r.startswith('window shorter than one common period')]
    covered_conversion=bool(conversion and conversion.get('applies') and conversion.get('reset_spacing_matches_declared'))
    if conversion and conversion.get('applies') and not covered_conversion:
        reasons.append('no complete conversion (two reset-slot starts of the declared reset) in the run'
                       if len(conversion.get('reset_slot_starts_s',[]))<2 else
                       f"reset repeats every {conversion['measured_conversion_periods']:.6g} clock periods, not the "
                       f'declared {count}')
    if not (reaches or covered_conversion):
        reasons.append('workload length not declared: the run stops before the bench\'s own stop and holds no '
                       'complete declared conversion')
    rule={'stop_s':float(stop),'bench_stop_s':float(bench[1]) if bench and bench[1] is not None else None,
          'reaches_bench_stop':reaches,'conversion':conversion,'covers_declared_conversion':covered_conversion,
          'input_condition':held,
          'periodic_sources':[{'source':q['source'],'period_s':float(q['period']),'start_s':float(q['start'])}
                              for q in frame['pulses']],
          'common_period_s':float(common) if common else None,'window_common_periods':whole,
          'covers_workload':not reasons,'not_covered_because':reasons}
    return {'window_s':[float(begin),float(end)],'workload_rule':rule}


def _reset_trace(capture, rec: dict, outputs, reset: dict, geometry: Path, *, resolver_for):
    """(times, values, consumed paths) of the declared reset node in the capture.

    netgen's own node correspondence (the `matching` query after LVS of the
    unresistored extraction against the A3 source, recorded in the run's
    netgen_reset.log with its LVS verdict) names the layout net; any node of
    that net's resistor network in the capture carries the reset."""
    logs=[Path(p) for p in outputs if Path(p).name=='netgen_reset.log']
    if len(logs)!=1 or logs[0].resolve().parent!=capture.path.resolve().parent:
        return None,None,[]
    try:
        text=logs[0].read_text(errors='replace')
    except OSError:
        return None,None,[]
    source=reset.get('node','').split('.',1)[-1]
    matches=[net for name,net in re.findall(r'^VIBEIC_MATCH (\S+) (\S+)[ \t]*$',text,re.M)
             if name==source]
    returncodes=re.findall(r'^netgen rc=(\d+)[ \t]*$',text,re.M)
    # R10: only netgen's own top-level verdict counts, never a sub-block match.
    finals=re.findall(r'^[ \t]*Final result:[ \t]*(.*)$',text,re.M)
    unique=r'(?:Circuits|Netlists) match uniquely(?: with port errors)?\.'
    if len(matches)!=1 or returncodes!=['0'] or not finals or not all(
            re.fullmatch(unique,f.strip(),re.I) for f in finals):
        return None,None,[logs[0]]
    net=matches[0]
    # "match uniquely with port errors": port mismatches do not change the
    # internal net pairing the reset node is read from; recorded, not hidden.
    rec['reset_match']={'source_node':source,'layout_net':net,'final_results':[f.strip() for f in finals],
                        'port_errors':any(re.search(r'(?i)port errors',f) for f in finals)}
    # Magic writes a generated (unlabelled) net name with a trailing '#';
    # its resistance extraction names that network without it.
    networks={net,net.rstrip('#')};names=set(networks)
    with geometry.open() as src:
        next(src)
        for line in src:
            row=json.loads(line)
            if row.get('network') in networks:names.update((row['node_a'],row['node_b']))
    resolver,_=_vector_resolver(*resolver_for[:2],rec,resolver_for[2])
    for node in sorted(names):
        vector=resolver(node).lower()
        if vector in capture.index:
            values=np.asarray(capture.values[:,capture.index[vector]])
            return np.asarray(capture.values[:,0]),values,[logs[0]]
    return None,None,[logs[0]]


def evaluate_row(row: dict, rules: list, width: Fraction|None, *, drc_qualified=False) -> dict:
    current=abs(row['current_a'])*1000
    if not math.isfinite(current): return {'status':'FAIL','detail':'nonfinite native current'}
    if row['is_contact']:
        supported=[r for r in rules if r['unit'] in ('mA/Cnt','mA/Via')]
        nx,ny=row.get('cuts_x'),row.get('cuts_y')
        if not supported or any(isinstance(n,bool) or not isinstance(n,int) or n<1 for n in (nx,ny)):
            return {'status':'NOT_MEASURED','detail':'actual contact count or source cut limit absent'}
        single=nx*ny==1
        if len(supported)>1:
            # Ambiguous rows cannot qualify a cut, but exceeding every
            # reported limit still proves a single-cut overload.
            upper_limit=max(float(rule['value']) for rule in supported)
            return {'status':'FAIL' if single and current>upper_limit else 'NOT_MEASURED',
                    'current_mA':current,'limit_mA':upper_limit,'source_rules':supported,
                    'detail':'multiple source cut limits','cuts':[nx,ny]}
        rule=supported[0];limit=float(rule['value'])
        # A whole-array current under one cut's limit is a conservative
        # upper-bound proof. An excess bound is inconclusive for an array.
        status='PASS' if current<=limit else 'FAIL' if single else 'NOT_MEASURED'
        return {'status':status,'current_mA':current,'limit_mA':limit,'source_rule':rule,
                'current_scope':'actual single cut' if single else 'whole-array upper bound only',
                'cuts':[nx,ny]}
    if width is None or width<=0:
        return {'status':'NOT_MEASURED','detail':'native integer/rational wire width absent'}
    candidates=[]
    for rule in rules:
        if 'width_gt_um' in rule and width<=Fraction(rule['width_gt_um']): continue
        if 'width_min_um' in rule and not Fraction(rule['width_min_um'])<=width<=Fraction(rule['width_max_um']): continue
        if rule['unit']=='mA': candidates.append((float(rule['value']),rule))
        elif rule['unit']=='mA/µm': candidates.append((float(Fraction(rule['value'])*width),rule))
    if len(candidates)!=1:
        # extresist partitions a DRC-clean drawn conductor into smaller
        # sheet-resistance tiles. A tile's width is not a new drawn wire.
        # Use a lower density than EVERY source drawable-width regime:
        # Imax/Wmax for the narrow regime, and Jmax for the wide regime.
        # This is a sufficient local-current bound, never a subminimum
        # fabrication rule or a reason to fail an excess upper bound.
        narrow=[r for r in rules if r['unit']=='mA' and 'width_min_um' in r and 'width_max_um' in r]
        wide=[r for r in rules if r['unit']=='mA/µm' and 'width_gt_um' in r]
        if (drc_qualified and len(rules)==2 and len(narrow)==len(wide)==1
                and Fraction(narrow[0]['width_max_um'])==Fraction(wide[0]['width_gt_um'])
                and width<Fraction(narrow[0]['width_min_um'])):
            density=min(Fraction(narrow[0]['value'])/Fraction(narrow[0]['width_max_um']),
                        Fraction(wide[0]['value']))
            limit=float(density*width)
            return {'status':'PASS' if current<=limit else 'NOT_MEASURED',
                    'current_mA':current,'limit_mA':limit,'width_um_exact':str(width),
                    'density_mA_per_um':current/float(width),'source_rules':[narrow[0],wide[0]],
                    'current_scope':'conservative sheet-partition density bound on native DRC-clean drawn wire',
                    'density_bound_mA_per_um_exact':str(density)}
        return {'status':'NOT_MEASURED','detail':'no unique source width/current regime'}
    limit,rule=candidates[0]
    return {'status':'PASS' if current<=limit else 'FAIL','current_mA':current,
            'width_um_exact':str(width),'density_mA_per_um':current/float(width),
            'limit_mA':limit,'source_rule':rule}


def _vector_resolver(project: Path, block: str, rec: dict, raw: Path):
    """Reconstruct the existing lossless A8 hierarchy from actual SPICE."""
    import _analog_a8_extraction_wrapper as wrapper
    source=project/f'phase3/analog/{block}/{block}.sp'
    declared=wrapper.native_ports(source.read_text(),block)
    interface=rec.get('interface') or {}
    native=interface.get('native_subckt')
    expected,rebuilt=wrapper.build_wrapper(raw.read_text(),native,declared)
    if interface!=rebuilt:raise ValueError('native current interface differs from extracted ports')
    input_paths=[Path(p) for p in rec.get('inputs_before',{})]
    wp=[p for p in input_paths if p.name=='interface.sp']
    pp=[p for p in input_paths if p.name=='post.sp']
    dp=([Path(rec['deck'])] if rec.get('deck') and Path(rec['deck']) in input_paths
        else [p for p in input_paths if p.name=='op.sp'])
    if len(wp)!=1 or len(pp)!=1 or len(dp)!=1 or wp[0].read_text()!=expected:
        raise ValueError('actual native current hierarchy inputs absent or changed')
    def instance(path,model):
        found=[line.split() for line in wrapper.logical_lines(path.read_text())
               if line.lower().startswith('x') and line.split()[-1].lower()==model.lower()]
        if len(found)!=1:raise ValueError('native DUT instance absent or ambiguous')
        return found[0]
    outer=instance(dp[0],block);inner=instance(pp[0],rebuilt['wrapper_subckt'])
    if inner[1:-1]!=declared or len(outer[1:-1])!=len(declared):
        raise ValueError('native current hierarchy aliases the declared interface')
    external=dict(zip((p.lower() for p in declared),(p.lower() for p in outer[1:-1])))
    ports=dict(zip((p.lower() for p in rebuilt['native_ports']),(p.lower() for p in rebuilt['instance_nodes'])))
    prefix=outer[0].lower()+'.'+inner[0].lower()+'.'
    def vector(node):
        node=node.lower()
        if node=='0':return '0'
        if node in ports:
            alias=ports[node]
            return external.get(alias,prefix+alias)
        return prefix+'xnative.'+node
    vector.native_prefix=prefix+'xnative.'  # the extracted subcircuit's instance path
    return vector,external


def mos_stress(source: str, topology: dict, block: str, raw: str,
               model_sources: list[str], voltages: dict, resolver) -> dict:
    """Measure native MOS pairs; source device identities own model roles."""
    import analog_lvs_comparison_prep as prep
    import _analog_a8_extraction_wrapper as wrapper
    letters=prep.topology_instance_letters(source,block,topology)
    typed={d['name'].lower():d for d in topology.get('devices',[])}
    models={}
    for line in wrapper.logical_lines(source):
        parts=line.split()
        if not parts or not parts[0].lower().startswith('x'):continue
        identity=parts[0][1:].lower()
        if letters.get(identity)!='M':continue
        call=prep._split_call(' '.join(parts[1:]))
        if not call or len(call[0])!=4:raise ValueError('source MOS terminals absent')
        role=typed[identity]['role'].lower();model=call[1].lower()
        previous=models.setdefault(model,{'role':role,'source_instances':[]})
        if previous['role']!=role:raise ValueError('source MOS model has ambiguous declared roles')
        previous['source_instances'].append(identity)
    if not models:return {'status':'NOT_APPLICABLE','detail':'no typed source MOS calls'}
    headers=collections.defaultdict(set)
    for text in model_sources:
        for line in wrapper.logical_lines(text):
            parts=line.split()
            if len(parts)>2 and parts[0].lower()=='.subckt' and parts[1].lower() in models:
                # Model parameter continuations belong to this same logical
                # card, after its terminals (the current foundry models do
                # this). Parameter names are not additional device pins.
                pins=re.split(r'\s+(?:params?:|[A-Za-z_]\w*\s*=)',
                              ' '.join(parts[2:]),maxsplit=1,flags=re.I)[0]
                headers[parts[1].lower()].add(tuple(p.lower() for p in pins.split()))
    for model in models:
        if headers[model]!={('d','g','s','b')}:
            raise ValueError('actual consumed MOS model does not declare d/g/s/b order: '+model)
    devices=[];extrema={}
    for line in wrapper.logical_lines(raw):
        parts=line.split()
        if not parts or not parts[0].lower().startswith('x'):continue
        call=prep._split_call(' '.join(parts[1:]))
        if not call or call[1].lower() not in models:continue
        nodes,model,_=call;model=model.lower()
        if len(nodes)!=4:raise ValueError('native MOS call does not have four declared terminals')
        vectors=dict(zip('dgsb',(resolver(node) for node in nodes)))
        values={terminal:voltages[vector.lower()] for terminal,vector in vectors.items()}
        pairs={pair:abs(values[pair[0]]-values[pair[1]]) for pair in ('gs','gd','gb','ds','db','sb')}
        if not all(math.isfinite(v)for v in [*values.values(),*pairs.values()]):
            raise ValueError('native MOS voltage pair nonfinite')
        devices.append({'instance':parts[0],'model':model,'role':models[model]['role'],
                        'terminal_vectors':vectors,'terminal_voltages_v':values,'pairs_v':pairs})
        bymodel=extrema.setdefault(model,{})
        for pair,value in pairs.items():
            if pair not in bymodel or value>bymodel[pair]['value_v']:
                bymodel[pair]={'value_v':value,'instance':parts[0]}
    if not devices:raise ValueError('native extracted MOS calls do not match typed source models')
    return {'status':'PASS','devices':devices,'source_models':models,'maxima_by_model':extrema,
            'scope':'actual terminal voltages at this supplied native OP only; no transient or omitted mission coverage'}


def grade_case(project: Path, setting: dict, limits: dict, aliases: dict, known: set,
               block: str|None=None, rating_context: dict|None=None,
               device_ratings: dict|None=None) -> tuple[dict,dict]:
    """Grade one native case against the source current-density table.

    The table is SG13G2 process spec 2.15 "Maximum Current Densities (11 years
    @105 C)", measurement condition A.v: "The maximum current density is
    determined via electromigration measurements as part of the process
    qualification procedure. The current density values given were estimated
    to reach less than 0.01% failure in 11years of operation at 105 C". The
    text names no waveform; reading it as a DC (average-current)
    electromigration rating is ours, not the PDK's words. An OP current is compared
    directly. In a transient window every segment's peak within the limit is
    PASS (the average cannot exceed the peak; a peak bound needs no
    stationarity). A net average above the limit over the window AND over each
    of its two halves is FAIL (a start-up transient alone cannot produce it).
    Anything else above the limit (one half only, or peak above with average
    within) is NOT_MEASURED (the source states no AC/peak rule), with the
    whole and half-window numbers recorded.
    """
    import analog_real_corner_sweep as sweep
    receipt_path=_path(project,setting.get('receipt'));rec=_read(receipt_path)
    views={}
    def consume(path):
        path=Path(path).resolve()
        views[str(path)]={'path': str(path)};return path
    consume(receipt_path)
    outputs=rec.get('outputs') or {}
    logs=[Path(p) for p in outputs if p.endswith('/native.log')]
    if len(logs)==1:
        consume(logs[0])
        transcript=logs[0].read_text(errors='replace')
        native_fail=any(sweep._scan_analysis_failures(transcript)) or re.search(r'(?i)fatal error|simulation(?:\(s\))? aborted|timestep too small',transcript)
        if native_fail:
            return {'status':'FAIL','detail':'native electrical analysis failed','receipt':str(receipt_path)},views
        if rec.get('returncode')==124:
            return {'status':'NOT_MEASURED','detail':'native electrical analysis exceeded its execution bound',
                    'receipt':str(receipt_path),'native_returncode':124,'producer_status':rec.get('status')},views
        if rec.get('returncode') not in (None,0):
            return {'status':'FAIL','detail':'native electrical analysis failed','receipt':str(receipt_path)},views
    analysis=rec.get('analysis') or {'kind':'OP'}
    transient=str(analysis.get('kind','OP')).upper()=='TRAN'
    stored_capture=native_capture(rec,transient=transient)
    captures=[stored_capture]
    currents=[Path(p) for p in outputs if p.endswith('/currents.jsonl')]
    if len(logs)!=1 or len(captures)!=1:
        raise ValueError('native log/capture absent or ambiguous')
    for p in [*logs,*captures,*currents]:consume(p)
    text=logs[0].read_text(errors='replace')
    native_fail=any(sweep._scan_analysis_failures(text)) or re.search(r'(?i)fatal error|simulation(?:\(s\))? aborted|timestep too small',text)
    if rec.get('returncode')!=0 or native_fail:
        return {'status':'FAIL','detail':'native electrical analysis failed','receipt':str(receipt_path)},views
    if rec.get('status')!='PASS':
        raise ValueError('native electrical measurements incomplete')
    rating=native_rating_context(text,rating_context,rec.get('source_binding') or {})
    if block is not None:
        expected=project/f'phase3/analog/{block}/{block}.sp'
        if not expected.is_file():
            raise ValueError('native current case is not this block source DUT')
        consume(expected)
    geometry=consume(_path(project,setting.get('geometry')))
    with geometry.open() as src:
        header=json.loads(next(src));geometry_rows=[json.loads(line) for line in src]
    if setting.get('unit_binding'):
        binding_path=consume(_path(project,setting['unit_binding']));binding=_read(binding_path)
        if binding.get('status')!='PASS' or binding.get('all_original_fields_identical') is not True:
            raise ValueError('lossless source-unit binding did not pass')
        consume(binding['projection']['path'])
        if geometry!=Path(binding['projection']['path']).resolve():
            raise ValueError('unit binding describes another geometry projection')
        consume(binding['original_geometry']['path'])
        raw=consume(binding['original_electrical']['path'])
    else:
        raw=consume(_path(project,setting.get('spice')))
    if setting.get('extraction_receipt'):
        extract_path=consume(_path(project,setting['extraction_receipt']));extract=_read(extract_path)
        if extract.get('returncode')!=0:
            raise ValueError('native geometry extraction failed')
        if block is not None:
            gds=project/f'phase3/analog/{block}/{block}.gds'
            if not gds.is_file():
                raise ValueError('native extracted geometry is not this block layout')
            consume(gds)
    drc_qualified=False
    drc_qualification=None
    pv_path=_path(project,setting['pv_receipt']) if setting.get('pv_receipt') and block is not None else None
    if pv_path is not None and not pv_path.is_relative_to(Path(project).resolve()):
        # Only this project's own row can say this block's layout is DRC clean.
        drc_qualification={'record':str(pv_path),'qualified':False,
                           'detail':'physical-verification record is outside this project'}
    elif pv_path is not None:
        # The block physical-verification row (A6) owns "DRC clean": the bound
        # is qualified exactly when that row's own result for this block is
        # PASS. Its record is read, never re-judged here.
        consume(pv_path);pv=_read(pv_path)
        if 'native_metrics' in pv:  # the step result, one record per block
            record=(pv.get('native_metrics') or {}).get(block) or {}
            steps=[s for s in pv.get('native_steps') or [] if str(s.get('name','')).split('.')[-1]==block]
            verdict=steps[0].get('status') if len(steps)==1 else None
            row=pv.get('name')
        else:  # one block's own result
            record=pv.get('metrics') or {};verdict=pv.get('status');row=pv.get('name')
        native=((record.get('drc') or {}).get('native')) or {}
        drc_qualified=verdict=='PASS' and native.get('block')==block
        drc_qualification={'record':str(pv_path),'row':row,'block_status':verdict,'qualified':drc_qualified,
                           'authority':(native.get('union') or {}).get('rule'),
                           'authoritative_runsets':native.get('authoritative_runsets'),
                           'deferred_by_authority':(native.get('union') or {}).get('deferred_by_capability_control')}
    try: scale=Fraction(header['scale_um_numerator'],header['scale_um_denominator'])
    except (KeyError,TypeError,ZeroDivisionError):raise ValueError('source exact geometry scale absent')
    if scale<=0:raise ValueError('nonpositive native geometry scale')
    if struct.unpack('f',struct.pack('f',float(scale)))[0]!=header.get('scale_um'):
        raise ValueError('exact CIF units differ from recorded native scale')
    bucket=collections.defaultdict(list)
    corrected,ideals,same,ideal_groups=resistor_aliases(header,geometry_rows)
    segment_currents={}
    for row in geometry_rows:
        if not row['is_contact']:
            for dimension in ('width','length'):
                q=row.get(dimension+'_grid')
                if isinstance(q,bool) or not isinstance(q,int) or q<=0 or q*header['scale_um']!=row.get(dimension+'_um'):
                    raise ValueError('integer geometry differs from native partition dimension')
        if not corrected or not row['ideal_short']:
            key=(row['node_a'],row['node_b'],row['type'],row['resistance_ohm'])
            bucket[key].append(row)
    spice_text=raw.read_text()
    resolver,external=_vector_resolver(project,block,rec,raw) if block is not None else (None,{})
    posts=[Path(p) for p in rec.get('inputs_before',{}) if Path(p).name=='post.sp']
    elements=library_body_elements(consume(posts[0]),skip=(raw,)) if len(posts)==1 else {}
    vectors={inst:vector for inst,(_,vector) in saved_body_vectors(
        spice_text,resolver.native_prefix,elements).items()} if resolver is not None else {}
    optional_vectors=set(vectors.values())
    if transient:
        settings_paths=[Path(p) for p in rec.get('inputs_before',{}) if Path(p).name=='settings.json']
        source_settings=_read(settings_paths[0]) if len(settings_paths)==1 else {}
        if source_settings.get('analysis')!=analysis:
            raise ValueError('transient analysis differs from its source settings')
        deck_path=Path(rec.get('deck') or next((p for p in rec.get('inputs_before',{}) if Path(p).name=='op.sp'),''))
        from _analog_a8_extraction_wrapper import logical_lines
        deck_text=deck_path.read_text()
        commands=[line.split()[1:] for line in logical_lines(deck_text)
                  if line.lower().startswith('.tran ')]
        expected=[analysis[key] for key in ('step_s','stop_s','start_s')]
        if len(commands)!=1 or list(map(float,commands[0]))!=expected:
            raise ValueError('transient analysis differs from the executed native deck')
        if rating['native_temperature_c'] is not None and rating['native_temperature_c']!=analysis.get('temperature_c'):
            raise ValueError('transient temperature differs from the native transcript')
        ran=(rec.get('source_binding') or {}).get('source_testbench')
        bench=setting.get('testbench')
        capture=NativeRaw(captures[0],optional_vectors=optional_vectors)
        reset_trace=None
        declared=setting.get('workload') or {}
        executed_workload=analysis.get('workload') or {}
        declaration_gap=None
        try:
            if not bench or not ran or _path(project,bench)!=_path(project,ran) \
                    or str(_path(project,ran)) not in {str(Path(p).resolve()) for p in rec.get('inputs_before',{})}:
                raise ValueError('the case bench is not the testbench the native run executed')
            bench_path=consume(_path(project,bench))
            bench_text=bench_path.read_text()
            if not bench_text.strip():
                raise ValueError('source testbench is empty')
            if executed_workload:
                # Reuse the producer's circuit projection: a path match alone
                # does not prove the currently supplied bench drove this capture.
                from analog_em_wire_currents import tran_deck
                if block is None:
                    raise ValueError('conversion testbench has no source block')
                rebuilt, rebuilt_analysis=tran_deck(
                    project,block,bench_path,deck_path.parent/'post.sp',analysis['temperature_c'],
                    step_s=analysis['step_s'],clock_source=executed_workload.get('clock_source'),
                    workload=executed_workload)
                # Body save cards follow .save all; they do not drive the DUT.
                save='\n.save all\n'
                if (save not in deck_text or rebuilt.split(save,1)[0]!=deck_text.split(save,1)[0]
                        or rebuilt_analysis['workload_rule']['bench_stop_s']
                        !=(analysis.get('workload_rule') or {}).get('bench_stop_s')):
                    raise ValueError('source testbench differs from the executed conversion deck')
            if declared!=executed_workload:
                raise ValueError('case workload differs from the executed settings')
            if isinstance(declared.get('reset'),dict):
                reset_trace=_reset_trace(capture,rec,outputs,declared['reset'],geometry,resolver_for=(project,block,raw))
                for path in reset_trace[2]:consume(path)
                reset_trace=reset_trace[:2] if reset_trace[0] is not None else None
            workload=transient_workload(deck_text,bench_text,declared,
                                        project=project,reset_trace=reset_trace)
        except (OSError,ValueError) as exc:
            declaration_gap='declared workload refused: '+str(exc)
            workload=transient_workload(deck_text,workload={'clock_source':executed_workload.get('clock_source')})
            workload['workload_rule']['covers_workload']=False
            workload['workload_rule']['not_covered_because'].append(declaration_gap)
        window=workload['window_s']
        producer_window=analysis.get('window_s')
        if window!=producer_window:
            rule=workload['workload_rule']
            conversion=rule.get('conversion') or {}
            clock=workload_frame(deck_text,executed_workload.get('clock_source'))['clock'] if (
                conversion.get('applies') or declaration_gap) else None
            # A logged conversion can lose its declaration or reset correspondence before grading.
            # Keep its in-deck observation for rechecking current, without granting coverage.
            if (clock and not rule['covers_declared_conversion']
                    and isinstance(producer_window,list) and len(producer_window)==2
                    and all(type(t) in (int,float) and math.isfinite(t) for t in producer_window)
                    and window[0]<=producer_window[0]<producer_window[1]<=rule['stop_s']
                    and round((Fraction(producer_window[1])-Fraction(producer_window[0]))/
                              clock['period'])==executed_workload.get('periods')):
                window=producer_window
            else:
                return {'status':'NOT_MEASURED','receipt':str(receipt_path),'workload_covered':False,
                        'workload_rule':rule,'producer_window_s':producer_window,
                        'detail':'producer window differs from the executed deck\'s workload window '
                                 +str(window)},views
        voltages=capture.row()
        voltage_names=[name for name in capture.names if name!='time' and name not in optional_vectors]
        voltage_stats=dict(zip(voltage_names,window_statistics(capture,window,
                           [(name,'0',1) for name in voltage_names])))
        voltage_stats['0']={'min':0.,'max':0.,'avg':0.,'rms':0.,'peak_abs':0.,'abs_avg':0.}
    else:
        voltages=read_op_capture(captures[0],optional_vectors=optional_vectors);voltage_stats={}
    results=[];excluded=collections.Counter();ranges={}
    # Recompute every current from the actual native capture and circuit.
    bound=bind_native_resistors(header,geometry_rows,spice_text)
    spice={parts[0].lower():(parts[1:3],resistance) for parts,_,resistance in bound}
    body_currents={}
    if transient:
        if resolver is None:raise ValueError('transient current requires its native hierarchy resolver')
        saved_bodies={inst:vector for inst,vector in vectors.items() if vector in capture.index}
        body_currents={inst:None for inst,vector in vectors.items() if vector in capture.ambiguous_vectors}
        expressions=[(resolver(parts[1]),resolver(parts[2]),resistance) for parts,_,resistance in bound]
        expressions+=[(vector,'0',1.0) for vector in saved_bodies.values()]
        middle=(window[0]+window[1])/2
        statistics,first,second=window_statistics_many(
            capture,[tuple(window),(window[0],middle),(middle,window[1])],expressions)
        count=len(bound)
        for i,inst in enumerate(saved_bodies,count):
            stats=(statistics[i],first[i],second[i])
            body_currents[inst]=stats if all(stats) else None
        statistics,first,second=statistics[:count],first[:count],second[:count]
        halves=zip(first,second)
        native_stats={parts[0].lower():stats for (parts,_,_),stats in zip(bound,statistics)}
        native_halves={parts[0].lower():list(pair) for (parts,_,_),pair in zip(bound,halves)}
    else:
        body_currents={inst:voltages[vector] for inst,vector in vectors.items() if vector in voltages}
    mapping_gap=None
    try:
        if len(currents)!=1:
            raise ValueError('native current mapping absent or ambiguous')
        with currents[0].open('rb') as stream:
            for lineno,line in enumerate(stream,1):
                try:
                    mapping=json.loads(line)
                    key=(mapping['node_a'],mapping['node_b'],mapping['type'],mapping['resistance_ohm'])
                    if not bucket[key]:raise ValueError('current has no native geometry row')
                    row=bucket[key][-1]
                    name=mapping['spice_resistor']
                    if not isinstance(name,str):raise ValueError('current mapping has no native resistor name')
                    name=name.lower()
                    nodes,resistance=spice[name]
                    if nodes!=mapping['spice_nodes'] or resistance!=mapping['spice_resistance_ohm'] or resistance<=0:
                        raise ValueError('current mapping differs from native SPICE resistor')
                    if not ((same(nodes[0],row['node_a']) and same(nodes[1],row['node_b'])) or
                            (same(nodes[1],row['node_a']) and same(nodes[0],row['node_b']))):
                        raise ValueError('native resistor endpoints differ from geometry')
                    native_mohm=struct.unpack('f',struct.pack('f',(0 if corrected else .5)+header['resist_scale']*row['ext_resistance_value']))[0]
                    if float(format(native_mohm/1000,'.6g'))!=resistance:
                        raise ValueError('native SPICE resistance differs from emitted EXT geometry row')
                    if resolver is not None and [resolver(n) for n in nodes]!=mapping['voltage_vectors']:
                        raise ValueError('native voltage vectors do not address the actual resistor endpoints')
                    if transient:
                        current_stats=native_stats[name]
                        half_stats=native_halves[name]
                        if current_stats!=mapping.get('current_statistics_a') or half_stats!=mapping.get('current_statistics_halves_a'):
                            raise ValueError('current statistics differ from the actual native time grid')
                        value=current_stats['peak_abs']
                        va,vb=[voltage_stats[v.lower()] for v in mapping['voltage_vectors']]
                        low,high=min(va['min'],vb['min']),max(va['max'],vb['max'])
                    else:
                        va,vb=[voltages[v.lower()] for v in mapping['voltage_vectors']]
                        if [va,vb]!=mapping['voltage_v'] or (va-vb)/resistance!=mapping['current_a']:
                            raise ValueError('current mapping differs from actual native voltage/resistance')
                        value=(va-vb)/resistance;low,high=min(va,vb),max(va,vb)
                        segment_currents[name]=(nodes,value)
                    bucket[key].pop()
                    del spice[name]
                    span=ranges.setdefault(row['network'],{'min_v':low,'max_v':high,'sampled_endpoints':0})
                    span['min_v']=min(span['min_v'],low);span['max_v']=max(span['max_v'],high);span['sampled_endpoints']+=2
                    material=aliases.get(row['type']) or aliases.get(row.get('type_long'))
                    if not material:
                        if row['type'] not in known:raise ValueError('native material is not declared by extraction technology')
                        excluded[row['type']]+=1;continue
                    if material not in limits:raise ValueError('foundry interconnect current limit absent: '+material)
                    width=None if row['is_contact'] else row.get('width_grid',0)*scale
                    verdict=evaluate_row(dict(row,current_a=value),limits[material],width,
                                         drc_qualified=drc_qualified)
                    if transient:
                        verdict['current_statistics_a']=current_stats
                        verdict['current_statistics_halves_a']=half_stats
                        verdict['current_scope']='measured transient window; peak comparison is a sufficient DC-capacity upper bound only'
                        if verdict['status']=='FAIL':
                            verdict['numeric_peak_comparison']='ABOVE_DC_TABLE'
                            averages=[evaluate_row(dict(row,current_a=stats['avg']),limits[material],width,
                                                   drc_qualified=drc_qualified)
                                      for stats in (current_stats,*half_stats)]
                            keys=('status','current_mA','limit_mA','current_scope')
                            verdict['average_comparison']={k:averages[0].get(k) for k in keys}
                            verdict['half_average_comparisons']=[{k:a.get(k) for k in keys} for a in averages[1:]]
                            if averages[0].get('limit_mA'):
                                verdict['average_ratio']=averages[0]['current_mA']/averages[0]['limit_mA']
                            verdict['peak_ratio']=verdict['current_mA']/verdict['limit_mA']
                            verdict['rms_mA']=current_stats['rms']*1000
                            if all(a['status']=='FAIL' for a in averages):
                                # The source rating (2.15, measurement condition A.v) is an
                                # electromigration DC rating; the net average above it over
                                # the window and over each of its halves is a measured
                                # violation that no start-up transient alone produces.
                                verdict['detail']='window and half-window average currents exceed the source electromigration rating'
                            else:
                                verdict['status']='NOT_MEASURED'
                                verdict['detail']=('peak exceeds the DC table and the average does not exceed it over the '
                                                   'window and both halves; no source AC/lifetime derating rule is supplied')
                    results.append(dict(verdict,material=material,resistor=mapping['spice_resistor'],network=row['network']))
                except (ValueError,KeyError,TypeError) as exc:
                    if mapping_gap is None:
                        mapping_gap=f'invalid current mapping at line {lineno}: {exc}'
        if mapping_gap is not None:raise ValueError(mapping_gap)
        if spice or any(bucket.values()):raise ValueError('native resistor/geometry/current multiplicity differs')
        for row in ideals:
            material=aliases.get(row['type']) or aliases.get(row.get('type_long'))
            if material:
                results.append({'status':'NOT_MEASURED','material':material,'network':row['network'],
                                'detail':'ideal interconnect current is not measured by voltage/resistance'})
            elif row['type'] in known:excluded[row['type']]+=1
            else:raise ValueError('native ideal material is not declared by extraction technology')
    except (OSError,ValueError,KeyError,TypeError) as exc:
        # A saved body vector can establish a violation without a wire mapping.
        # Never use partial wire currents for the terminal KCL fallback.
        body_results=resistor_body_currents(spice_text,device_ratings or {},{},ideal_groups,
                                            transient=transient,saved=body_currents,body_models=elements)
        if not any(r['status']=='FAIL' for r in results+body_results):raise
        return {'status':'FAIL','numeric_status':'FAIL','measurement_status':'NOT_MEASURED',
                'receipt':str(receipt_path),'graded_segments':len(results),
                'violations':[r for r in results if r['status']=='FAIL'],
                'resistor_body_results':body_results,
                'interconnect_results':results,'rating_context':rating,
                'provenance_gap':str(exc),'scope':'known DC violations; remaining population unmeasured'},views
    # The PDK also rates resistor bodies (current per um of width). A body's
    # current is the current its terminal node receives from the extracted
    # wire segments there (KCL); a body not measurable that way is NOT_MEASURED.
    bodies=rated_resistor_bodies(spice_text,device_ratings or {},elements)
    body_results=resistor_body_currents(spice_text,device_ratings or {},segment_currents,
                                        ideal_groups,transient=transient,saved=body_currents,body_models=elements)
    states=[r['status'] for r in results]+[b['status'] for b in body_results]
    # No graded wire segment is no interconnect measurement, whatever the bodies show.
    numeric_status=('FAIL' if 'FAIL' in states else 'NOT_MEASURED'
                    if not results or 'NOT_MEASURED' in states else 'PASS')
    # Convention flow/rtl_conventions.json#analog_em_workload_window: the
    # window and its coverage are recomputed above from the executed deck,
    # the bench and the case's declared workload. A window that does not
    # cover the workload can FAIL (a measured violation stands), never PASS.
    rule=workload['workload_rule'] if transient else {}
    covered=not transient or rule.get('covers_workload') is True
    status=('FAIL' if numeric_status=='FAIL' else 'PASS'
            if numeric_status=='PASS' and rating['qualification_status']=='PASS' and covered
            else 'NOT_MEASURED')
    workload_detail=None if covered else '; '.join(rule.get('not_covered_because') or [])
    ungraded={m:b for m,b in bodies.items() if any(r['model']==m and r['status']=='NOT_MEASURED' for r in body_results)}
    completion_gap = None
    try:
        roles={}
        if block is not None:
            topology=project/f'phase3/analog/{block}/topology.json'
            if topology.is_file():
                consume(topology);roles=_read(topology).get('rails') or {}
        rail_vectors=setting.get('rails') or {net:external.get(str(net).lower(),str(net).lower()) for net in roles.values()}
        feeds={net:voltages[vector.lower()] for net,vector in rail_vectors.items() if vector.lower() in voltages}
        feed_ranges={}
        if transient:
            for role,net in roles.items():
                vector=rail_vectors.get(net,'').lower()
                if vector in voltage_stats:
                    stat=voltage_stats[vector];feed_ranges[net]={'min_v':stat['min'],'max_v':stat['max']}
                    feeds[net]=stat['min'] if role.lower() in ('vss','gnd','ground') else stat['max']
            supply_stats=supply_wave_statistics(capture,window,deck_path.read_text(),
                                               source_settings.get('supplies') or {},external)
        stress={}
        if block is not None:
            try:
                texts=[Path(p).read_text() for p in rec.get('inputs_before',{})
                       if Path(p).suffix.lower() in ('.lib','.sp','.spice') and Path(p).is_file()]
                stress=mos_stress((project/f'phase3/analog/{block}/{block}.sp').read_text(),
                                  _read(project/f'phase3/analog/{block}/topology.json'),block,
                                  raw.read_text(),texts,voltages,resolver)
                if transient and stress.get('status')=='PASS':
                    pairs=('gs','gd','gb','ds','db','sb');expressions=[]
                    for device in stress['devices']:
                        vectors=device['terminal_vectors']
                        expressions.extend((vectors[pair[0]],vectors[pair[1]],1) for pair in pairs)
                    maxima=window_statistics(capture,window,expressions);position=0;models={}
                    for device in stress['devices']:
                        device.pop('terminal_voltages_v',None)
                        device['terminal_voltage_ranges_v']={terminal:voltage_stats[vector]
                            for terminal,vector in device['terminal_vectors'].items()}
                        device['pairs_v']={pair:maxima[position+i]['peak_abs'] for i,pair in enumerate(pairs)}
                        position+=len(pairs)
                        for pair,value in device['pairs_v'].items():
                            prior=models.setdefault(device['model'],{}).get(pair,{'value_v':-1})
                            if value>prior['value_v']:models[device['model']][pair]={'value_v':value,'instance':device['instance']}
                    stress.update(maxima_by_model=models,window_s=window,
                                  scope='actual MOS terminal extrema over the supplied native transient window')
            except (OSError,ValueError,KeyError,TypeError) as exc:
                stress={'status':'NOT_MEASURED','detail':str(exc)}
    except (OSError,ValueError,KeyError,TypeError) as exc:
        if numeric_status != 'FAIL':raise
        completion_gap = str(exc)
        roles={};feeds={};feed_ranges={};rail_vectors={};stress={};supply_stats={}
    return {'status':status,'numeric_status':numeric_status,'measurement_status':'PASS',
            'resistor_bodies':bodies,'resistor_body_results':body_results,
            **({'detail':'resistor bodies not fully graded: '+', '.join(
                f"{m} {sum(r['model']==m and r['status']=='NOT_MEASURED' for r in body_results)} of "
                f"{b['count']} ({b['rating'].get('symbol', 'rating unavailable')}"
                + (f" {b['rating']['value']} mA/µm)" if 'value' in b['rating'] else ')')
                for m,b in sorted(ungraded.items()))} if ungraded else {}),
            'receipt':str(receipt_path),'graded_segments':len(results),
            'violations':[r for r in results if r['status']=='FAIL'],
            'interconnect_results':results,'provenance_gap':completion_gap,
            'unmeasured':[r for r in results if r['status']=='NOT_MEASURED'],
            'native_drc_bound_partitions':sum('density_bound_mA_per_um_exact' in r for r in results),
            'drc_qualification':drc_qualification,
            'non_interconnect_materials':dict(excluded),'conditions':rec.get('source_binding',{}),
            'rating_context':rating,
            'ideal_connections':{'count':len(ideals),'alias_groups':ideal_groups,
                                 'current_scope':'ideal connection currents are not inferred from zero resistance'},
            'pg_voltage_ranges':ranges,'feed_voltages':feeds,'feed_vectors':rail_vectors,'rail_roles':roles,
            **({'analysis':analysis,'feed_voltage_ranges':feed_ranges,
                 'supply_statistics':supply_stats,
                 'current_statistics_file':str(currents[0]),
                 'integration':'piecewise-linear integration on actual adaptive native time points'} if transient else {}),
            'mos_stress':stress,
            **({'workload_covered':covered,'workload_rule':rule,
                **({'reset_match':rec['reset_match']} if rec.get('reset_match') else {}),
                **({'detail':workload_detail} if workload_detail else {})} if transient else {}),
            'scope':rec.get('scope','selected native DC case')},views


def read_technology(project: Path, value, container: str, work: Path) -> tuple[str,dict]:
    """Fetch and retain the actual transitive Magic source used for materials."""
    target=_path(project,value)
    include=re.compile(r'^\s*include\s+(\S+)\s*$',re.M)
    files={}
    if target.is_file():
        def read(path):
            path=path.resolve()
            if str(path) in files:return
            text=path.read_text();files[str(path)]=text
            for name in include.findall(text):
                child=path.parent/name
                read(child if child.suffix else child.with_suffix('.tech'))
        read(target);root=str(target)
    else:
        import analog_a6_native_pv as pv
        fetch="""import re,json\nfrom pathlib import Path\nf={}\ndef visit(p):\n p=p.resolve()\n if str(p) in f:return\n t=p.read_text();f[str(p)]=t\n for n in re.findall(r'^\\s*include\\s+(\\S+)\\s*$',t,re.M):\n  c=p.parent/n;visit(c if c.suffix else c.with_suffix('.tech'))\nr=Path(__PATH__).resolve();visit(r)\nprint('EM_TECH='+json.dumps({'root':str(r),'files':f}))\n""".replace('__PATH__',repr(str(target)))
        rc,out,err=pv._docker_exec(container,'python3 -c '+shlex.quote(fetch),
                                    marker='EM_TECH=')
        if rc:raise ValueError('native extraction technology unavailable: '+err)
        messages=[x[len('EM_TECH='):] for x in out.splitlines() if x.startswith('EM_TECH=')]
        if len(messages)!=1:raise ValueError('native material source closure absent')
        closure=json.loads(messages[0]);files=closure['files'];root=closure['root']
    def flatten(path,stack=()):
        if path in stack:raise ValueError('recursive Magic material source')
        def replace(m):
            child=Path(path).parent/m[1]
            if not child.suffix:child=child.with_suffix('.tech')
            return flatten(str(child),(*stack,path))
        return include.sub(replace,files[path])
    artifact=work/'magic_sources.json';artifact.write_text(json.dumps(files,indent=2)+'\n')
    return flatten(root),{str(artifact):{'path': str(artifact)}}


def _limit_document_text(pdf: Path, work: Path) -> tuple[str, dict]:
    """Extract the actual bound PDF with an installed converter, no text override."""
    import shutil
    converter = shutil.which('pdftotext')
    ghostscript = None
    if not converter:
        ghostscript = shutil.which('gs')
        if not ghostscript:
            cached = {str(p.resolve()) for p in Path('/nix/store').glob('*-ghostscript*/bin/gs')
                      if p.is_file() and os.access(p, os.X_OK)}
            if len(cached) > 1:
                raise ValueError('installed PDF extraction executable is ambiguous')
            ghostscript = next(iter(cached), None)
    if converter:
        command = [converter, '-layout', str(pdf), '-']
    elif ghostscript:
        converter = ghostscript
        command = [converter, '-q', '-dSAFER', '-dBATCH', '-dNOPAUSE',
                   '-sDEVICE=txtwrite', '-sOutputFile=-', str(pdf)]
    else:
        # Preserve the original unavailable-tool behavior (and caller mocks).
        command = ['pdftotext', '-layout', str(pdf), '-']
    converted = subprocess.run(command, capture_output=True, text=True, check=True)
    text = work/'process_limits.txt'; text.write_text(converted.stdout)
    receipt = work/'limit_document_extraction.json'
    receipt.write_text(json.dumps({'source_pdf': {'path': str(pdf)},
        'converter': {'path': converter}, 'argv': command,
        'returncode': getattr(converted, 'returncode', 0),
        'text': {'path': str(text)}}, indent=2)+'\n')
    views = {str(p): {'path': str(p)} for p in (text, receipt)}
    if converter:
        views[converter] = {'path': converter}
    return converted.stdout, views


def run(project: Path, block: str, setting: dict, *, container: str='', output_dir: Path|None=None) -> dict:
    project=Path(project).resolve();views={};outputs=[];cases=[]
    work=output_dir or project/'continuations/native-em-check'/f'{block}-{uuid.uuid4().hex[:12]}'
    work=Path(work);work.mkdir(parents=True,exist_ok=True)
    try:
        source=_path(project,setting.get('limits_source'));meta=_read(source)
        pdf=_path(project,meta['copy'])
        if not pdf.is_file():raise ValueError(f'foundry limit PDF copy absent: {pdf}')
        for p in [source,pdf]:views[str(p)]={'path': str(p)}
        document,extraction_views=_limit_document_text(pdf,work)
        views.update(extraction_views)
        limits=parse_process_limits(document)
        device_ratings=parse_device_ratings(document)
        rating=process_rating_context(document)
        if rating:rating.update(source_pdf=str(pdf))
        technology,source_views=read_technology(project,setting.get('magic_tech'),container,work)
        views.update(source_views)
        aliases,known=material_map(technology)
        if not aliases:raise ValueError('native material mapping absent')
        for item in setting.get('cases') or []:
            try:
                case,bound=grade_case(project,item,limits,aliases,known,block=block,rating_context=rating,
                                      device_ratings=device_ratings)
                views.update(bound);case['name']=item.get('name',Path(item.get('receipt','')).parent.name);cases.append(case)
            except (OSError,ValueError,KeyError,TypeError) as exc:
                cases.append({'status':'NOT_MEASURED','name':item.get('name'),'detail':str(exc)})
        required=set(setting.get('required_cases') or [])
        absent=sorted(required-{c.get('name') for c in cases})
        if absent:cases.append({'status':'NOT_MEASURED','detail':'declared mission cases absent','missing_cases':absent})
        states=[c['status'] for c in cases]
        status='FAIL' if 'FAIL' in states else 'NOT_MEASURED' if not states or 'NOT_MEASURED' in states else 'PASS'
        transient=any((case.get('analysis') or {}).get('kind','').upper()=='TRAN' for case in cases)
        record={'status':status,'detail':'source-bound native '+('transient' if transient else 'DC')+' interconnect EM','cases':cases,
                'limits':limits,'native_inputs':views,
                'scope':'only supplied native OP cases/transient windows; no omitted mission or lifetime extrapolation'}
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as exc:
        record={'status':'FAIL' if any(c.get('status')=='FAIL' for c in cases) else 'NOT_MEASURED',
                'detail':str(exc),'cases':cases,'native_inputs':views}
    target=work/'result.json';target.write_text(json.dumps(record,indent=2)+'\n');outputs.append(str(target));record['outputs']=outputs
    return record


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('project',type=Path);ap.add_argument('--block',required=True);ap.add_argument('--settings',type=Path,required=True);ap.add_argument('--container',default='');ap.add_argument('--out',type=Path)
    args=ap.parse_args();result=run(args.project,args.block,_read(args.settings),container=args.container,output_dir=args.out);print(json.dumps(result,indent=2));sys.exit({'PASS':0,'FAIL':1,'NOT_MEASURED':2}[result['status']])
