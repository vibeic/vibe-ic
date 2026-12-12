#!/usr/bin/env python3
"""Extract declared scan topology and production-test requirements."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


_TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".rst", ".adoc", ".asciidoc"}
_HEADING_RE = re.compile(r"^\s*(#{1,6})\s+(.+?)\s*$")
_SECTION_RE = re.compile(
    r"\b(?:dft\b.*\bscan|scan\b.*\b(?:topology|chains?))\b", re.I)
_SEPARATOR_CELL_RE = re.compile(r"^:?-{3,}:?$")
_UNRESOLVED_RE = re.compile(
    r"^(?:n/?a|none|unknown|tbd|todo|planned|pending|deferred|unspecified)$",
    re.I,
)
_ALIASES = {
    "name": {"name", "chain", "chain name", "chain_name", "id"},
    "length": {"length", "len", "flop count", "flop_count", "ff count",
               "ff_count", "depth", "num flops", "num_flops", "cells"},
    "scan_in": {"scan in", "scan_in", "scan-in", "scan in port",
                "scan_in_port", "si", "sin", "input port", "input_port"},
    "scan_out": {"scan out", "scan_out", "scan-out", "scan out port",
                 "scan_out_port", "so", "sout", "output port", "output_port"},
    "clock": {"clock", "clk", "scan clock", "scan_clock", "shift clock",
              "shift_clock", "clock domain", "clock_domain"},
    "frequency_mhz": {"frequency mhz", "frequency_mhz",
                      "shift frequency mhz", "shift_frequency_mhz",
                      "shift freq mhz", "shift_freq_mhz"},
}
_REQUIRED_COLUMNS = {"name", "length", "scan_in", "scan_out", "clock"}
_IDENTIFIER = r"[A-Za-z_][A-Za-z0-9_$]*"
_REQUIREMENT_RE = re.compile(
    r"\b(?:requires?|required|must|shall|needs?|mandatory)\b|必须|必須|应当|應當|應|应|要求|须|須|需|要|請|请", re.I)
_SCAN_TERM = r"(?<![A-Za-z0-9_])scan(?:nable)?(?![A-Za-z0-9_])"
_DFT_TERM = r"(?<![A-Za-z0-9_])(?:dft|atpg)(?![A-Za-z0-9_])"
_SCAN_RE = re.compile(_SCAN_TERM + r"|(?<![A-Za-z0-9_])scan[_-]|扫描|掃描", re.I)
_DFT_OBJECT_RE = re.compile(
    _SCAN_TERM + "|" + _DFT_TERM + r"|\bdesign[-\s]+for[-\s]+test(?:ability)?\b"
    r"|扫描|掃描|可测试性|可測試性", re.I)
_TEST_TOPIC_RE = re.compile(
    _SCAN_TERM + "|" + _DFT_TERM + r"|(?<![A-Za-z0-9_])(?:scan|dft|atpg)(?=[_-])|\b(?:production|manufacturing)[-\s]+test(?:s|ing)?\b"
    r"|\bdesign[-\s]+for[-\s]+test(?:ability)?\b"
    r"|扫描|掃描|可测试性|可測試性|(?:量[产產]|生[产產]|[制製]造)[测測][试試]", re.I)
_PARAMETER_SCAN_RE = re.compile(
    r"\b(?:clock[-\s]+period|frequency|voltage|temperature|parameter|corner)[-\s]+scan\b"
    r"|(?:时钟周期|時脈週期|周期|週期|频率|頻率|电压|電壓|温度|溫度|参数|參數)(?:扫描|掃描)", re.I)
_INTENT_OPTION_RE = re.compile(
    r"\b(?:may|might|could|optional(?:ly)?|future|later\s+revision|examples?|tutorials?)\b"
    r"|可选|可選|选配|選配|可能|未来|未來|将来|將來|后续|後續|以后|以後|示例|範例|例如|举例|舉例|教程|教學", re.I)
_INTENT_PENDING_RE = re.compile(
    r"\b(?:unknown|tbd|todo|pending|undecided|unresolved|decide|deciding|whether|if|options?)\b|\bunder\s+review\b|\bnot\s+(?:yet\s+)?decided\b"
    r"|待|未定|尚未|是否|未(?:确认|確認|确定|確定|决|決|说明|說明)", re.I)
_INTENT_CARRY_RE = re.compile(
    r"\b(?:include[sd]?|implement(?:s|ed)?|incorporate[sd]?|contain[sd]?|use[sd]?|support(?:s|ed)?|carr(?:y|ies)|"
    r"provide[sd]?|deliver(?:s|ed)?|insert(?:s|ed)?|replace[sd]?|stitch(?:es|ed)?)\b"
    r"|采用|採用|包含|包括|实施|實施|实现|實現|具备|具備|交付|提供|纳入|納入|计入|計入|插入|替换|替換|串接|支持|加入|进行|進行|做", re.I)
_INTENT_NEGATIVE_RE = re.compile(
    r"\bnot\s+(?:(?:currently|explicitly|necessarily|yet)\s+)?(?:(?:be|to)\s+)?(?:require[sd]?|need(?:ed)?|include[sd]?|insert(?:ed)?|implement(?:ed)?|present|part|use[sd]?|carry|applicable|planned)\b"
    r"|\b(?:exclude[sd]?|omit(?:s|ted)?|remove[sd]?|out\s+of\s+scope|prohibited|forbidden)\b"
    r"|(?:不|无|無|毋)(?:需要|需|须|須|要求|采用|採用|包含|包括|实施|實施|做|交付|交)|删除|刪除|取消|省略|排除", re.I)
_INTENT_ADMIN_OBJECT_RE = re.compile(
    r"\b(?:reports?|plans?|strateg(?:y|ies)|estimates?|stud(?:y|ies)|analys[ie]s|proposals?|drawings?|diagrams?|doc(?:ument)?s?|spec(?:ification)?s?)\b"
    r"|方案|策略|报告|報告|说明|說明|成本|估算|计划|計畫|图纸|圖紙|图表|圖表|绘图|繪圖|图解|圖解|框图|框圖|方块图|方塊圖|文档|文檔|文件", re.I)
_INTENT_ADMIN_ACTION_RE = re.compile(
    r"\b(?:reports?|stud(?:y|ies)|estimates?|proposals?|evaluat\w*|consider\w*|discuss\w*)\b"
    r"|评估|評估|研究|估算|讨论|討論|比較|比较|分析|提案|咨询|諮詢|询问|詢問|报告|報告", re.I)
_INTENT_DELIVERY_RE = re.compile(
    r"\b(?:acceptance|deliverables?|delivery\s+(?:items|scope|includes)|contract\s+(?:includes|covers))\b|验收|驗收|交付(?:项|項|内容|內容|清单|清單|范围|範圍)", re.I)
_INTENT_SCOPE_RE = re.compile(
    r"\b(?:includ\w*|requir\w*|options?|scope|deliver\w*|revision|contract)\b|需求|要求|范围|範圍|交付|本版|这版|這版", re.I)
_NON_CURRENT_RE = re.compile(r"\b(?:if|may|might|could|optional|future|example|tutorial)\b", re.I)
_POLARITY_RE = re.compile(r"\b(?:not|no|never|neither|nor|without)\b|\bnon[-\s]|-free\b|不|无|無|毋|未|没|沒|非|排除|禁止", re.I)
_INTERFACE_MODE_RE = re.compile(
    r"\b(?:pin|port|signal)\s+(?:selects?|controls?|enables?)\s+(?:the\s+)?"
    r"(?:scan(?:\s+(?:shift|capture|test))?|dft|atpg)\s+mode"
    r"(?:\s+(?:in|during)\s+(?:test|scan)\s+operation)?[.!]?\s*$", re.I)
_TEST_HEADS = {
    "chain", "chains", "insertion", "logic", "circuit", "circuits", "circuitry",
    "implementation", "netlist", "architecture", "topology", "access", "mode", "capability",
    "flop", "flops", "flip-flop", "flip-flops", "cell", "cells", "ff", "ffs",
    "test", "testing", "pattern", "patterns", "result", "results",
}
_CJK_TEST_HEAD = r"(?:逻辑|邏輯|电路|電路|能力|网表|網表|架构|架構|结构|結構|拓扑|拓撲|链|鏈|正反器|触发器|觸發器|寄存器|暫存器|模式|测试|測試|向量|结果|結果)"
_CJK_TEST_HEAD_RE = re.compile(_CJK_TEST_HEAD + "$")
_FAULT_MODELS = {
    "stuck_at": (r"\bstuck[- ]at\s+faults?\b", None),
    "transition": (r"\btransition\s+faults?\b", "early_atpg"),
    "path_delay": (r"\bpath[- ]delay\s+faults?\b", "requires_path_atpg"),
    "small_delay": (r"\bsmall[- ]delay\s+(?:defects?|faults?)\b", "requires_sdd"),
}


def _test_objects(text: str):
    objects = []
    for match in _DFT_OBJECT_RE.finditer(text):
        before = text[:match.start()]
        governor = re.search(r"\b([A-Za-z][A-Za-z-]*)\s+(?:of|for|about|on)\s+(?:[\w-]+\s+){0,6}$", before, re.I)
        if (governor and governor.group(1).lower() not in _TEST_HEADS
                and not re.search(r"\b(?:requires?|needs?|must|shall)\s+", governor.group(0), re.I)):
            continue
        if re.search("(?:" + _INTENT_ADMIN_OBJECT_RE.pattern + r")(?:中(?:的)?|的|关于|關於)\s*$", before):
            continue
        after = text[match.end():]
        boundary = re.search(r"[.,;!?:()，。；！？：（）]|或|和|與|与|並|并|是|為|为|\b(?:and|or|of|for|with|in|at|to|by|from|is|are|was|were|has|have|will|would|can|could|may|might|should|remain[sd]?|stays?|not|never)\b|"
                             + _REQUIREMENT_RE.pattern + "|" + _INTENT_CARRY_RE.pattern + "|" + _INTENT_PENDING_RE.pattern, after, re.I)
        head = after[:boundary.start()] if boundary else after
        if _INTENT_ADMIN_OBJECT_RE.search(head):
            continue
        words = re.findall(r"[A-Za-z][A-Za-z0-9-]*", head)
        if words and words[-1].lower() not in _TEST_HEADS:
            continue
        if re.search(r"[\u3400-\u9fff]", head) and not _CJK_TEST_HEAD_RE.search(head.strip()):
            continue
        objects.append(match)
    return objects


def _clauses(text: str):
    return re.split(r"[;；,，]|\s+(?:and|but|however)\s+|并且|並且|且|但是|但", text, flags=re.I)


def _leading_frame(clauses):
    leading = []
    for clause in clauses:
        if _test_objects(clause):
            break
        leading.append(clause)
    return " ".join(leading)


def _optional_frame(frame):
    return any(match.group(0).lower() not in {"may", "might", "could"}
               and re.fullmatch(r"\W*(?:(?:for|as|in)\s+)?(?:(?:an?|the|this)\s+)?",
                                frame[:match.start()].rsplit(":", 1)[-1], re.I)
               for match in _INTENT_OPTION_RE.finditer(frame))


_DELIVERY_ONLY_RE = re.compile(
    r"\b(?:packages?|packaging|bare[-\s]+dies?|chip[-\s]+on[-\s]+board|wire[-\s]?bond\w*|bond(?:ing)?\s+(?:map|pads?|diagram)"
    r"|shuttle|slots?|gel[-\s]?pak|tape[-\s]+and[-\s]+reel|assembly)\b|封裝|封装|裸晶|打線|打线", re.I)
_SCOPE_SUBJECT = (r"(?:(?:a|the|production|manufacturing)\s+)?"
                  r"(?:scan(?:\s+(?:insertion|chains?))?|dft|atpg|packag(?:e|ing))")
_SCOPE_EXCLUSION_RE = re.compile(
    rf"{_SCOPE_SUBJECT}\s+(?:is|and\s+{_SCOPE_SUBJECT}\s+are)\s+"
    r"(?:out\s+of\s+scope|outside\s+the\s+(?:prototype|design|delivery|release)\s+scope)\.", re.I)


def _delivery_only(text: str) -> bool:
    """A sentence about package or die delivery, with no test topic, states no test intent."""
    return bool(_DELIVERY_ONLY_RE.search(text)) and not _TEST_TOPIC_RE.search(text)


def _unsettled_polarity(text: str) -> bool:
    clauses = _clauses(text)
    if _optional_frame(_leading_frame(clauses)):
        return False
    return any(_POLARITY_RE.search(clause)
               and (_test_objects(clause) or _INTENT_DELIVERY_RE.search(text))
               and not _denied_test_claim(clause) for clause in clauses)


def _presence_scope(tail: str) -> bool:
    tail = tail.strip().rstrip(".!。").strip()
    if not tail:
        return True
    if re.fullmatch(r"(?:在|於|于|用于|用於)(?:本|该|該|此)?(?:设计|設計|芯片|晶片|网表|網表|实现|實現|硬件|硬體)(?:中)?", tail):
        return True
    scope = re.fullmatch(r"(?:for|in|within|with|on|by)\s+(.+)", tail, re.I)
    if not scope or re.search(r"\b(?:of|for|in|with|to|from|by|on)\b", scope.group(1), re.I):
        return False
    words = re.findall(r"[A-Za-z][A-Za-z0-9-]*", scope.group(1))
    modifiers = {"a", "an", "the", "this", "our", "current", "delivered", "final", "full",
                 "internal", "functional", "production", "manufacturing", "scan", "dft", "atpg"}
    return bool(words and all(word.lower() in modifiers for word in words[:-1])
                and words[-1].lower() in _TEST_HEADS | {
                    "design", "chip", "device", "revision", "release", "hardware", "silicon", "rtl"})


def _open_test_intent(text: str) -> bool:
    pending = list(_INTENT_PENDING_RE.finditer(text))
    question = text.rstrip().endswith(("?", "？")) and _REQUIREMENT_RE.search(text)
    if _test_objects(text) and (pending or question):
        return True
    for marker in pending:
        scope = text[marker.end():] if marker.group(0).lower() in {"whether", "是否"} else text
        if _INTENT_SCOPE_RE.search(scope) or _INTENT_CARRY_RE.search(scope):
            return True
    return False


def _delivered_test_claim(text: str) -> bool:
    objects = _test_objects(text)
    if not objects:
        return False
    modifiers = (r"(?:\s+(?:a|an|the|following|one|two|three|any|all|each|every|full|internal|functional|production|serial|necessary)"
                 r"|\s+\d+|全|完整|内部|內部|压缩|壓縮|可)*\s*$")
    complement = r"(?:\s+(?:with|by|as|into)|为|為)?"
    method = r"(?:\s+(?:production|manufacturing)[-\s]+test(?:s|ing)?\s+(?:by|using|through|with))?"
    subject = r"\s*(?:(?:scan|dft|atpg|" + "|".join(sorted(_TEST_HEADS)) + r")\s+|" + _CJK_TEST_HEAD + r"\s*){0,3}"
    for match in objects:
        before, after = text[:match.start()], text[match.end():]
        if _INTENT_ADMIN_ACTION_RE.search(before) or _INTENT_ADMIN_OBJECT_RE.search(after):
            continue
        if re.search("(?:" + _INTENT_CARRY_RE.pattern + ")" + complement + modifiers, before, re.I):
            return True
        if re.search("(?:" + _REQUIREMENT_RE.pattern + r")(?:\s+be)?" + method + modifiers, before, re.I):
            return True
        predicate = re.match(subject + r"(?:(?:is|are)\s+|(?:must|shall|will)\s+(?:be\s+)?)"
                             r"(?:" + _INTENT_CARRY_RE.pattern + ")", after, re.I)
        if predicate and _presence_scope(after[predicate.end():]):
            return True
        predicate = re.match(subject + r"(?:(?:is|are)\s+|(?:must|shall|will)\s+(?:be\s+)?)?"
                             r"(?:required|mandatory|needed|present)\b", after, re.I)
        if predicate and _presence_scope(after[predicate.end():]):
            return True
        predicate = re.match(subject + r"(?:是|为|為|必须|必須|需要|要求)\s*(?:被)?(?:" + _INTENT_CARRY_RE.pattern + ")", after)
        if predicate and _presence_scope(after[predicate.end():]):
            return True
        if re.match(subject + r"(?:是|为|為)?(?:必需|必须|必須|需要|要求)(?:的)?[。.!]?\s*$", after):
            return True
    return False


#: The words with which a document forbids (not merely does not request) a test object.
_PROHIBITION_EN = r"prohibited|forbidden"
_PROHIBITION_CJK = r"不得|禁止"
_PROHIBITION_RE = re.compile(r"\b(?:" + _PROHIBITION_EN + r"|(?:must|shall)\s+not)\b|" + _PROHIBITION_CJK, re.I)


def _denied_test_claim(text: str) -> bool:
    action = (r"(?:\b(?:not|\w+n['’]t)\s+(?:(?:be|to)\s+)?|(?:不(?:应|應)?|" + _PROHIBITION_CJK + r")\s*)"
              r"(?:" + _INTENT_CARRY_RE.pattern + ")")
    modifiers = r"(?:\s+(?:the|any|all|internal|production|full|serial)|全|内部|內部|任何)*\s*$"
    for match in _test_objects(text):
        before, after = text[:match.start()], text[match.end():]
        if re.search("(?:" + _INTENT_NEGATIVE_RE.pattern + "|" + action + ")" + modifiers, before, re.I):
            return True
        if re.search(r"\b(?:no|without)" + modifiers, before, re.I):
            return True
        subject = r"\s*(?:(?:" + "|".join(sorted(_TEST_HEADS)) + r")\s+)?"
        if re.match(subject + r"(?:(?:is|are|must|shall|will|should)\s+)?not\s+(?:be\s+)?"
                    r"(?:required|planned|needed|included|present|implemented)\b", after, re.I):
            return True
        if re.match(subject + r"(?:(?:is|are)\s+|(?:must|shall|will|should)\s+be\s+)"
                    r"(?:excluded|removed|omitted|" + _PROHIBITION_EN + r"|out\s+of\s+scope)\b", after, re.I):
            return True
    return False


def _prose_sentences(text: str, source: str) -> List[Tuple[str, dict]]:
    statements, paragraph = [], []
    section, in_fence, headings, in_table, table_valid = "", False, [], False, False

    def flush():
        if paragraph:
            citation = {"document": source, "section": section, "row_line": paragraph[0][0]}
            for sentence in re.split(r"(?<=[.!?])\s+|(?<=[。！？])", " ".join(line for _, line in paragraph)):
                if not sentence.strip():
                    continue
                statements.append((sentence, citation))
            paragraph.clear()

    lines = text.splitlines()
    for number, line in enumerate(lines, 1):
        if re.match(r"^\s*(```|~~~)", line):
            flush()
            in_fence = not in_fence
            in_table = False
        elif not in_fence:
            headers = _cells(line)
            separators = _cells(lines[number]) if number < len(lines) else []
            if (headers and _column_map(headers) is not None and len(headers) == len(separators)
                    and all(_SEPARATOR_CELL_RE.fullmatch(cell) for cell in separators)):
                flush()
                in_table = True
                table_valid = _table_at(lines, number - 1, source, section, "") is not None
            if in_table:
                if headers:
                    statements.append((line.strip(), {"document": source, "section": section,
                                                       "row_line": number, "table": True,
                                                       "table_valid": table_valid}))
                    continue
                in_table = False
            heading = _HEADING_RE.match(line)
            if heading or not line.strip():
                flush()
                if heading:
                    depth, title = len(heading.group(1)), heading.group(2).strip()
                    while headings and headings[-1][0] >= depth:
                        headings.pop()
                    headings.append((depth, title))
                    section = " / ".join(title for _, title in headings)
                    statements.append((title, {"document": source, "section": section,
                                               "row_line": number, "heading": True}))
            else:
                paragraph.append((number, line.strip()))
    flush()
    return statements


def _negated(text: str, start: int, end: int) -> bool:
    before, after = text[:start], text[end:]
    negative_list = re.search(r"\b(?:no|without)\s+(.+)$", before, re.I)
    if negative_list:
        terms = re.split(r",|\band\b|\bor\b", negative_list[1], flags=re.I)
        if all(not term.strip() or any(re.fullmatch(pattern, term.strip(), re.I)
               for pattern, _ in _FAULT_MODELS.values()) for term in terms):
            return True
    return bool(re.search(r"\b(?:no|without|not)\s+(?:[\w-]+\s+){0,3}$", before, re.I)
                or re.match(r"\s*(?:(?:is|are|must|shall|will|should|may)\s+)?not\s+(?:be\s+)?(?:required|planned|used|implemented|needed)\b", after, re.I))


def _production_scan(statements: List[Tuple[str, dict]], scanned: List[str],
                     table_chains: Optional[List[dict]] = None) -> Optional[dict]:
    mentions = []
    for text, source in statements:
        topic = text if _test_objects(text) else _PARAMETER_SCAN_RE.sub("", text)
        if (not _test_objects(text) and re.search(r"(?:扫描|掃描)中", topic)
                and re.search(r"\b(?:ns|ps)\b", topic, re.I)
                and re.search(r"\bcorner\b", topic, re.I)
                and re.search(r"最小(?:量測|量测|測量|测量)(?:週期|周期)", topic)):
            topic = re.sub(r"(?:扫描|掃描)中", "", topic)
        if _TEST_TOPIC_RE.search(topic):
            mentions.append((text, source))
    if not mentions and not table_chains:
        return None

    required, excluded, denied, pending, contextual, unsettled = [], [], [], [], [], []
    blocks = {}
    for text, source in statements:
        prose_uncertainty = (_INTENT_PENDING_RE.search(text) and _test_objects(text))
        if ((not source.get("table") or not source.get("table_valid") and prose_uncertainty)
                and not _INTENT_OPTION_RE.search(source["section"])):
            blocks.setdefault(source["document"], []).append((text, source))
    for text, source in mentions:
        if source.get("table"):
            continue
        if _INTENT_OPTION_RE.search(source.get("section", "")):
            excluded.append((text, source))
            continue
        context = blocks[source["document"]]
        unresolved = [(sentence, citation) for sentence, citation in context
                      if not _delivery_only(sentence)
                      and (_open_test_intent(sentence) or _unsettled_polarity(sentence))]
        if unresolved and not source.get("heading"):
            pending.append((text, source))
            contextual.extend(unresolved)
            continue
        if source.get("heading"):
            continue
        if not _test_objects(text):
            pending.append((text, source))
            continue
        # Read a complete, standalone exclusion before splitting coordinated
        # subjects. Other test statements and topology tables retain their say.
        if len(mentions) == 1 and not table_chains and _SCOPE_EXCLUSION_RE.fullmatch(text):
            excluded.append((text, source))
            continue
        # Polarity belongs to the claim about the delivered test object,
        # rather than to another obligation in the same sentence.
        clauses = _clauses(text)
        frame = _leading_frame(clauses)
        if _INTENT_ADMIN_ACTION_RE.search(frame):
            pending.append((text, source))
            continue
        if _optional_frame(frame):
            excluded.append((text, source))
            continue
        if re.search(r"\b(?:if|unless|whether)\b|如果|假如|若|是否", frame, re.I):
            pending.append((text, source))
            continue
        for clause in (clause for clause in clauses if _TEST_TOPIC_RE.search(clause)):
            if not _test_objects(clause):
                pending.append((text, source))
            elif _INTENT_PENDING_RE.search(clause) or clause.rstrip().endswith(("?", "？")):
                pending.append((text, source))
                unsettled.append((text, source))
            elif re.search(r"\b(?:if|unless|when|means|would)\b", clause[:_test_objects(clause)[0].start()], re.I):
                # A consequence ("a low grade means the chip needs scan") states no current intent.
                pending.append((text, source))
            elif _denied_test_claim(clause):
                denied.append((text, source))
                excluded.append((text, source))
            elif _INTENT_OPTION_RE.search(clause):
                excluded.append((text, source))
            elif _delivered_test_claim(clause):
                required.append((text, source))
            else:
                pending.append((text, source))
                if not _INTERFACE_MODE_RE.search(clause):
                    unsettled.append((text, source))

    # A typed topology table is a declaration even without a modal sentence.
    # Prose exclusions still prevent an example/optional table becoming DFT.
    if table_chains and not excluded:
        required.extend(("", chain["source"]) for chain in table_chains)
    # An explicit denial of the test object settles the intent by itself,
    # whatever other sentences leave open; a positive claim anywhere, or an
    # unsettled clause in the denying sentence itself, still contradicts it.
    clean_denial = bool(denied) and not any(record in pending or record in unsettled for record in denied)
    status = ("NOT_REQUIRED" if clean_denial and not required
              else "UNDETERMINED" if contextual or unsettled or required and denied
              else "REQUIRED" if required
              else "UNDETERMINED" if pending or not excluded
              else "NOT_REQUIRED")
    for record in contextual:
        if record not in mentions:
            mentions.append(record)
    evidence = [{"literal": text, "source": source} for text, source in mentions]
    sources = []
    for _text, source in mentions:
        if source not in sources:
            sources.append(source)
    fields = {
        "dft_intent_status": status,
        "dft_intent_evidence": evidence,
        "dft_present": True if status == "REQUIRED" else False if status == "NOT_REQUIRED" else None,
        "scan_required": (True if status == "REQUIRED" and (table_chains or any(_SCAN_RE.search(text) for text, _ in required))
                          else False if status == "NOT_REQUIRED" else None),
        "scan_chains": [],
        "scan_topology_sources": sources,
        "scan_topology_scan": {"documents_scanned": scanned, "documents_scanned_count": len(scanned),
                               "declarations_found": len(required),
                               "extracted_by": "l20_dft_scan_topology_extract.extract_dft_scan_topology"},
    }
    if status != "REQUIRED":
        fields["dft_intent_reason"] = (
            "DFT intent is undetermined from the source documents; Phase 1 expert reading is required."
            if status == "UNDETERMINED" else
            "The source mentions DFT only as an exclusion, option, future work or example.")
        return fields

    controls = {key: set() for key in ("scan_enable", "scan_in", "scan_out", "clock")}
    resets, chain_counts, models, functional, rejected = set(), set(), set(), {}, set()
    conventional = {"scan_enable": ("scan_enable", "input"), "scan_in": ("scan_in", "input"),
                    "scan_out": ("scan_out", "output")}
    roles = {"scan_enable": "enable", "scan_in": "(?:in|input)", "scan_out": "(?:out|output)"}
    for text, source in statements:
        section = source.get("section", "")
        if not (_INTENT_OPTION_RE.search(text) or _INTENT_OPTION_RE.search(section)
                or _INTENT_NEGATIVE_RE.search(section) or _POLARITY_RE.search(section)
                or re.search(r"\brejected\b", section, re.I)
                or re.search(r"\b(?:if|unless)\b", text, re.I)):
            assignment = re.search(rf"\bwith\s+`({_IDENTIFIER})`\s+at\s+([01])\s*,", text, re.I)
            if (assignment and re.search(r"\bfunctional\s+(?:behavio[u]?r|operation)\b", text, re.I)
                    and re.search(r"\b(?:retain(?:s|ed)?|preserve[sd]?)\b", text, re.I)):
                claim = text[assignment.end():].strip()
                affirmative = not text[:assignment.start()].strip() and (re.fullmatch(
                    rf"(?:the\s+)?(?:{_IDENTIFIER}\s+)?(?:must|shall|will)\s+(?:retain|preserve)\s+"
                    r"(?:all\s+)?functional\s+(?:behavio[u]?r|operation)"
                    r"(?:,\s*reset\s+behavio[u]?r\s+and\s+timing\s+requirements\s+"
                    r"in\s+the\s+other\s+design\s+documents)?[.!]?", claim, re.I)
                    or re.fullmatch(r"(?:all\s+)?functional\s+(?:behavio[u]?r|operation)\s+"
                        r"(?:is|must\s+be|shall\s+be|will\s+be)\s+(?:retained|preserved)[.!]?", claim, re.I))
                if affirmative:
                    functional.setdefault(assignment[1], set()).add(int(assignment[2]))
                else:
                    rejected.add((assignment[1], int(assignment[2])))
        if not _NON_CURRENT_RE.search(text) and not re.search(r"\b(?:not|no|without)\b", text, re.I):
            for match in re.finditer(rf"`({_IDENTIFIER})`\s+is\s+([^,.;]+)", text, re.I):
                known = conventional.get(match.group(1).lower())
                if known and re.search(rf"\b{known[1]}\b", match.group(2), re.I):
                    controls[known[0]].add(match.group(1))
            for role, label in roles.items():
                pattern = rf"\bscan[- _]+{label}(?:\s+(?:input|output|pin|signal|port))?\s+(?:is\s+)?`({_IDENTIFIER})`"
                controls[role].update(re.findall(pattern, text, re.I))
            for pattern in (
                rf"`({_IDENTIFIER})`\s+(?:pin\s+)?as\s+(?:the\s+)?scan\s+shift\s+and\s+capture\s+clock\b",
                rf"\bscan\s+clock\s+(?:is\s+)?`({_IDENTIFIER})`",
            ):
                controls["clock"].update(re.findall(pattern, text, re.I))
            if re.search(r"\bscan\s+shift(?:ing)?\b", text, re.I):
                resets.update((name, int(value)) for name, value in re.findall(
                    rf"\bhold\s+(?:the\s+)?(?:active[- ](?:high|low)\s+)?(?:functional\s+)?reset\s+`({_IDENTIFIER})`\s+at\s+([01])\b", text, re.I))
            for count in re.findall(r"\b(?:provide|requires?)\s+(one|single|two|[0-9]+)\s+(?:serial\s+)?scan\s+chains?\b", text, re.I):
                chain_counts.add({"one": 1, "single": 1, "two": 2}.get(count.lower(), int(count) if count.isdigit() else None))
        if _REQUIREMENT_RE.search(text) and not _NON_CURRENT_RE.search(text):
            for model, (pattern, flag) in _FAULT_MODELS.items():
                if any(not _negated(text, match.start(), match.end()) for match in re.finditer(pattern, text, re.I)):
                    models.add(model)
                    if flag:
                        fields[flag] = True
    chain = {key: next(iter(values)) for key, values in controls.items() if len(values) == 1}
    fields["scan_chains"] = [{**chain, "source": sources[0]}] if chain_counts == {1} else []
    if table_chains is not None:
        names = [declared["name"].casefold() for declared in table_chains]
        conflicts = (any(len(values) > 1 for values in controls.values())
                     or len(names) != len(set(names))
                     or bool(chain_counts and chain_counts != {len(table_chains)})
                     or any(key in declared and declared[key] != value
                            for declared in table_chains for key, value in chain.items()))
        fields["scan_chains"] = [] if conflicts else [
            {**declared, **chain, "source": declared["source"]} for declared in table_chains]
    if len(resets) == 1:
        signal, value = next(iter(resets))
        fields["test_mode"] = {"reset": {"signal": signal, "shift_value": value}}
    values = {chain["scan_enable"]: next(iter(functional[chain["scan_enable"]]))
              for chain in fields["scan_chains"] if chain.get("scan_enable") in functional
              and len(functional[chain["scan_enable"]]) == 1
              and (chain["scan_enable"], next(iter(functional[chain["scan_enable"]]))) not in rejected}
    if values:
        fields.setdefault("test_mode", {})["functional_values"] = values
    fields["fault_models"] = sorted(models)
    return fields


def _cells(line: str) -> List[str]:
    stripped = line.strip()
    if "|" not in stripped:
        return []
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _normal(value: str) -> str:
    # Markdown emphasis/backticks are presentation.  Underscore is syntax in
    # canonical headers such as ``scan_in`` and must survive normalisation.
    value = re.sub(r"[`*]", "", value.strip().lower())
    return re.sub(r"\s+", " ", value)


def _column_map(headers: List[str]) -> Optional[Dict[str, int]]:
    found: Dict[str, int] = {}
    for index, raw in enumerate(headers):
        value = _normal(raw)
        for canonical, aliases in _ALIASES.items():
            if value in aliases:
                if canonical in found:
                    return None
                found[canonical] = index
    return found if _REQUIRED_COLUMNS.issubset(found) else None


def _positive_decimal_integer(value: str) -> Optional[int]:
    """Strict positive decimal, optionally with conventional 3-digit groups."""
    if not re.fullmatch(r"(?:[1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+)",
                        value):
        return None
    return int(value.replace(",", ""))


def _positive_decimal(value: str) -> Optional[float]:
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
        return None
    number = float(value)
    return number if number > 0 else None


def _table_at(lines: List[str], index: int, source: str,
              section: str, digest: str) -> Optional[Tuple[List[dict], int]]:
    headers = _cells(lines[index])
    if not headers or index + 1 >= len(lines):
        return None
    separators = _cells(lines[index + 1])
    if len(separators) != len(headers) or not all(
            _SEPARATOR_CELL_RE.fullmatch(cell) for cell in separators):
        return None
    columns = _column_map(headers)
    if columns is None:
        return None

    rows: List[dict] = []
    cursor = index + 2
    while cursor < len(lines):
        values = _cells(lines[cursor])
        if not values:
            break
        if len(values) != len(headers):
            return None
        selected = {key: values[pos].strip() for key, pos in columns.items()}
        if any(not value or _UNRESOLVED_RE.fullmatch(value)
               for value in selected.values()):
            return None
        length = _positive_decimal_integer(selected["length"])
        if length is None:
            return None
        row = {
            "name": selected["name"],
            "length": length,
            "scan_in": selected["scan_in"],
            "scan_out": selected["scan_out"],
            "clock": selected["clock"],
            "source": {
                "document": source,
                "section": section,
                "header_line": index + 1,
                "row_line": cursor + 1,
                "row_sha256": hashlib.sha256(
                    lines[cursor].encode("utf-8")).hexdigest(),
                "document_sha256": digest,
            },
        }
        if "frequency_mhz" in selected:
            frequency = _positive_decimal(selected["frequency_mhz"])
            if frequency is None:
                return None
            row["frequency_mhz"] = frequency
        rows.append(row)
        cursor += 1
    return (rows, cursor) if rows else None


def extract_dft_scan_topology(project: Path) -> Optional[Dict[str, Any]]:
    """Return one unambiguous typed declaration, otherwise ``None``.

    A documented IEEE 1149.1 test access port is carried as ``jtag_tap``.
    """
    from boundary_scan import declared_tap

    found = _scan_topology(Path(project))
    tap = declared_tap(Path(project))
    if tap is None:
        return _with_scan_decision(Path(project), found)
    fields = {**(found or {"dft_present": True}), "jtag_tap": tap}
    if (Path(project) / DECISIONS_REL).exists():
        fields["scan_decision_refused"] = (f"{DECISIONS_REL}#/dft: the documents declare a test access port; "
                                           "their test access decides")
    return fields


#: The implementation decisions the IC expert records in the design project (next to the
#: authored declaration), not in its input documents.
DECISIONS_REL = "plugin_output/implementation_decisions.json"


def _with_scan_decision(project: Path, found: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Add a recorded implementation decision to insert scan, only when the documents settle
    on no scan chain of their own (a documented chain always wins).

    The record is ``{"dft": {"reason": str, "scan_chains": [{"scan_enable", "scan_in",
    "scan_out", "clock"}], "test_mode": {"reset": {"signal", "shift_value"},
    "functional_values": {<scan_enable>: 0|1}}}}``; the functional level of the scan enable
    is what equivalence checking ties it to on both sides. It is
    carried into L20 with its reason and marked as an implementation decision. Only an
    absent record is silent: a record that cannot be applied is refused visibly
    (``scan_decision_refused``) and L20 stays as the documents leave it."""
    path = project / DECISIONS_REL
    if not path.exists():
        return found
    fields = dict(found or {})
    try:
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            raise ValueError(f"the record is unreadable: {type(exc).__name__}: {exc}") from exc
        if not isinstance(record, dict):
            raise ValueError("the record is not an object")
        if found is None:
            raise ValueError("the documents' scan declaration is unreadable or ambiguous")
        tables = [source for source in found.get("scan_topology_sources") or []
                  if isinstance(source, dict) and "header_line" in source]
        if found.get("scan_chains") or tables:
            raise ValueError("the documents declare scan topology; their declaration decides")
        status = found.get("dft_intent_status")
        if status not in ("NOT_REQUIRED", "REQUIRED") or (status == "REQUIRED" and found.get("scan_required") is not True):
            raise ValueError("the documents' scan declaration is unreadable or ambiguous")
        prohibited = [item.get("literal") for item in found.get("dft_intent_evidence") or []
                      if isinstance(item, dict) and _denied_test_claim(str(item.get("literal") or ""))
                      and _PROHIBITION_RE.search(str(item.get("literal") or ""))]
        if prohibited:
            raise ValueError(f"the documents forbid it: {prohibited[0]!r}")
        decision = record.get("dft")
        if not isinstance(decision, dict) or not str(decision.get("reason") or "").strip():
            raise ValueError("the decision states no reason")
        chains = decision.get("scan_chains")
        if (not isinstance(chains, list) or len(chains) != 1 or not isinstance(chains[0], dict)
                or any(not re.fullmatch(_IDENTIFIER, str(chains[0].get(key) or ""))
                       for key in ("scan_enable", "scan_in", "scan_out", "clock"))):
            raise ValueError("one chain with scan_enable, scan_in, scan_out and clock is required")
        reset = (decision.get("test_mode") or {}).get("reset") or {}
        if (not re.fullmatch(_IDENTIFIER, str(reset.get("signal") or ""))
                or type(reset.get("shift_value")) is not int or reset["shift_value"] not in (0, 1)):
            raise ValueError("the reset signal and its level during scan shift are required")
        functional = (decision.get("test_mode") or {}).get("functional_values") or {}
        level = functional.get(chains[0]["scan_enable"]) if isinstance(functional, dict) else None
        if type(level) is not int or level not in (0, 1):
            raise ValueError("the functional level of the scan enable (test_mode.functional_values) is required")
    except ValueError as exc:
        if found is None:
            # No reading of the documents to annotate; they decide as before. The flow
            # reports the unapplied record (flow_engine feature sources).
            return None
        fields["scan_decision_refused"] = f"{DECISIONS_REL}#/dft: {exc}"
        return fields
    source = DECISIONS_REL + "#/dft"
    chain = {key: chains[0][key] for key in ("scan_enable", "scan_in", "scan_out", "clock")}
    fields.update({
        "dft_intent_status": "REQUIRED",
        "dft_present": True,
        "scan_required": True,
        "scan_chains": [{**chain, "source": source}],
        "test_mode": {**(fields.get("test_mode") or {}),
                      "reset": {"signal": reset["signal"], "shift_value": reset["shift_value"]},
                      "functional_values": {chain["scan_enable"]: level}},
        "scan_decision": {"by": "implementation decision", "source": source,
                          "reason": str(decision["reason"]).strip(),
                          "documents_declared_chain": False},
    })
    fields["scan_topology_sources"] = [*fields.get("scan_topology_sources", []), source]
    fields.pop("dft_intent_reason", None)
    return fields


def _scan_topology(project: Path) -> Optional[Dict[str, Any]]:
    project = Path(project)
    docs_dir = project / "input" / "docs"
    if not docs_dir.is_dir():
        return None

    declarations: List[List[dict]] = []
    scanned: List[str] = []
    statements = []
    for path in sorted(docs_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in _TEXT_SUFFIXES:
            continue
        try:
            raw = path.read_bytes()
            text = raw.decode("utf-8", errors="strict")
            source = path.relative_to(project).as_posix()
        except (OSError, UnicodeError, ValueError):
            return None
        scanned.append(source)
        statements.extend(_prose_sentences(text, source))
        digest = hashlib.sha256(raw).hexdigest()
        lines = text.splitlines()
        headings: List[Tuple[int, str]] = []
        in_fence = False
        index = 0
        while index < len(lines):
            line = lines[index]
            if re.match(r"^\s*(```|~~~)", line):
                in_fence = not in_fence
                index += 1
                continue
            heading = _HEADING_RE.match(line) if not in_fence else None
            if heading:
                level, title = len(heading.group(1)), heading.group(2).strip()
                headings = [(depth, name) for depth, name in headings
                            if depth < level]
                headings.append((level, title))
                index += 1
                continue
            section = " / ".join(name for _depth, name in headings)
            if not in_fence and _SECTION_RE.search(section) and not _INTENT_OPTION_RE.search(section):
                parsed = _table_at(lines, index, source, section, digest)
                if parsed:
                    rows, index = parsed
                    declarations.append(rows)
                    continue
            index += 1

    production = _production_scan(statements, scanned,
                                  declarations[0] if len(declarations) == 1 else None)
    if production:
        if declarations:
            production["scan_topology_sources"].extend(chain["source"]
                for rows in declarations for chain in rows
                if chain["source"] not in production["scan_topology_sources"])
            if len(declarations) != 1:
                production["scan_chains"] = []
        return production

    # Multiple tables are ambiguous even when they happen to agree: there is
    # no source-owned precedence rule telling Phase 1 which declaration wins.
    if len(declarations) != 1:
        return None
    chains = declarations[0]
    names = [str(chain["name"]).casefold() for chain in chains]
    if len(names) != len(set(names)):
        return None
    return {
        "scan_chains": chains,
        "dft_present": True,
        "scan_topology_sources": [chain["source"] for chain in chains],
        "scan_topology_scan": {
            "documents_scanned": scanned,
            "documents_scanned_count": len(scanned),
            "declarations_found": 1,
            "extracted_by": ("l20_dft_scan_topology_extract"
                             ".extract_dft_scan_topology"),
        },
    }


__all__ = ["extract_dft_scan_topology"]
