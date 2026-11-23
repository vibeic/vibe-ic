"""window_statistics_many must equal, bit for bit, the original per-window reduction."""
import math

import numpy as np
import pytest
import _plugin_tree  # noqa: F401
import analog_native_em as em


def reference(raw, window, expressions, *, chunk=32):
    """The v1.47.20 window_statistics, kept verbatim as the oracle."""
    left=[e[0] for e in expressions];right=[e[1] for e in expressions]
    divisor=np.array([e[2] for e in expressions],dtype=float)
    count=len(expressions);integral=np.zeros(count);absolute=np.zeros(count);square=np.zeros(count)
    low=np.full(count,np.inf);high=np.full(count,-np.inf);duration=0.
    for dt,x,y,a,b in raw.segments(window,chunk):
        v0=(raw.take(x,left)-raw.take(x,right))/divisor
        v1=(raw.take(y,left)-raw.take(y,right))/divisor
        delta=v1-v0;u=v0+a[:,None]*delta;v=v0+b[:,None]*delta;weight=dt[:,None]
        integral+=np.sum(weight*(u+v)/2,axis=0)
        square+=np.sum(weight*(u*u+u*v+v*v)/3,axis=0)
        aa,bb=np.abs(u),np.abs(v);cross=u*v<0
        area=(aa+bb)/2
        np.divide(aa*aa+bb*bb,2*(aa+bb),out=area,where=cross)
        absolute+=np.sum(weight*area,axis=0)
        low=np.minimum(low,np.minimum(u,v).min(axis=0));high=np.maximum(high,np.maximum(u,v).max(axis=0))
        duration+=float(np.sum(dt))
    total=window[1]-window[0]
    assert math.isclose(duration,total,rel_tol=1e-12,abs_tol=0)
    return [{'avg':float(integral[i]/total),'abs_avg':float(absolute[i]/total),
             'rms':float(np.sqrt(square[i]/total)),'min':float(low[i]),'max':float(high[i]),
             'peak_abs':float(max(abs(low[i]),abs(high[i])))} for i in range(count)]


def capture(path, rng, points=2003, vectors=9):
    times=np.cumsum(rng.uniform(1e-9,3e-7,points));times[0]=0.
    data=np.column_stack([times,rng.normal(0,1,(points,vectors))])
    names=['time']+[f'v(n{i})' for i in range(vectors)]
    head=('Title: t\nPlotname: Transient Analysis\nFlags: real\n'
          f'No. Variables: {len(names)}\nNo. Points: {points}\nVariables:\n'
          +''.join(f'\t{i}\t{n}\tvoltage\n' for i,n in enumerate(names))+'Binary:\n')
    path.write_bytes(head.encode()+data.astype('<f8').tobytes())
    return em.NativeRaw(path),times


@pytest.mark.parametrize('seed',range(4))
@pytest.mark.parametrize('block',[1,33,4096])
def test_many_windows_equal_the_per_window_reference_bit_for_bit(tmp_path,seed,block):
    rng=np.random.default_rng(seed)
    raw,times=capture(tmp_path/'tran.raw',rng)
    exprs=[('n0','n1',1.0005),('n2','0',3.3),('0','n3',.7),('n4','n5',1e3),('n6','n6',2.)]
    start=float(times[17])+1e-10;stop=float(times[-40])-1e-10;middle=(start+stop)/2
    windows=[(start,stop),(start,middle),(middle,stop),(float(times[0]),float(times[-1]))]
    fused=em.window_statistics_many(raw,windows,exprs,block=block)
    for window,got in zip(windows,fused):
        assert got==reference(raw,window,exprs)  # exact float equality, every statistic
    assert em.window_statistics(raw,windows[0],exprs)==reference(raw,windows[0],exprs)


def test_refusals_are_unchanged(tmp_path):
    raw,times=capture(tmp_path/'tran.raw',np.random.default_rng(9))
    with pytest.raises(ValueError,match='does not cover'):
        em.window_statistics_many(raw,[(0.,float(times[-1])+1)],[('n0','0',1.)])
    with pytest.raises(ValueError,match='nonzero expression divisor'):
        em.window_statistics_many(raw,[(0.,float(times[-1]))],[('n0','0',0.)])


def test_many_expressions_over_many_vectors_bit_for_bit(tmp_path):
    rng=np.random.default_rng(42)
    raw,times=capture(tmp_path/'tran.raw',rng,points=777,vectors=60)
    names=[f'n{i}' for i in range(60)]+['0']
    exprs=[(names[rng.integers(61)],names[rng.integers(61)],float(rng.uniform(.1,1e4))) for _ in range(500)]
    start=float(times[3])+1e-11;stop=float(times[-5])-1e-11;middle=(start+stop)/2
    windows=[(start,stop),(start,middle),(middle,stop)]
    for window,got in zip(windows,em.window_statistics_many(raw,windows,exprs,block=100)):
        assert got==reference(raw,window,exprs)
