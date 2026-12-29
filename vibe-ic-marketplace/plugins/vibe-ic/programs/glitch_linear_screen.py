"""The linear screen of Step 70, solved once for all the aggressors of a victim.

glitch_noise._full_network_screen defines one linear RC network per aggressor: the same nets, resistors and capacitors
every time, with another driver switching. As ngspice decks these are separate circuits, so ngspice factors and steps the
same matrix once per aggressor. Here the network is assembled once and every aggressor is a right-hand side of it. No tool
of the flow does this: an ngspice run has one excitation, and the reduced networks of OpenSTA answer delays, not noise.

The equations are those of the deck, element for element: C dx/dt + G x = f, from rest. With a unit current into node k
the transform of node r is Z[r, k](s) = ((G + s C)^-1)[r, k], so an ideal source S(s) at an aggressor's driver node k
gives Z[r, k] / Z[k, k] S(s): the quiet resistance at that node is still in the matrix, in parallel with the ideal
source, where it changes nothing. A stepped aggressor is its edge behind its coupling capacitors c: Z c s S(s).

The responses come back from the transform along a hyperbola around the negative real axis (Weideman and Trefethen,
Parabolic and hyperbolic contours for computing the Bromwich integral, Mathematics of Computation 76, 2007). It holds for
every RC network: all its poles, like those of the edges, are real and not positive. Each point of the contour is one
sparse factorisation for all aggressors, there is no time step, and the error is that of the quadrature. Two contours
share the window; they are compared where they meet.

The screen's grid is a fixed share of its window, which the slowest edge or net sets, so a fast edge can peak and decay
between two of its times. A sum of decaying exponentials is smooth in the logarithm of the time, so the responses are
also taken on a logarithmic grid from far below the fastest edge, and each sample of the table is the highest value from
its time to the next one's, both included. At the sample before any instant every aggressor then has at least its value
of every age its window allows there, so neither the sum of the peaks nor the windowed sum is below the network's."""
from contextlib import contextmanager
import ctypes
import functools
import math
import os

#: Quadrature error of a contour, as a power of e of the swing: sets its number of points, each one factorisation. This is
#: the accuracy of the solution; AGREE only finds a solution that went wrong.
ERROR = -16
#: First time looked at, as a fraction of the fastest edge's time constant: no node is above that fraction of its source yet.
EARLIEST = 1e-3
#: Relative distance of two times wherever the grid of the screen is coarser than that.
FINE = 0.02
#: Largest difference of the two contours where they meet, as a fraction of the aggressor's swing.
AGREE = 1e-5
#: Right-hand sides per call of the solver: few enough to stay in the processor's cache.
COLUMNS = 4


def network(setup, elements):
    """(G, C, driver node per aggressor or None, coupling vector per stepped aggressor, watched nodes) of one copy."""
    import numpy as np
    from scipy.sparse import coo_matrix
    index = {}

    def at(name):
        return index.setdefault(name, len(index))
    conductances, capacitors = [], []
    for res, caps, pins in elements["nets"]:
        conductances += [(at(a), at(b), 1 / ohm) for _, a, b, ohm in res if a != b]
        capacitors += [(at(node), None, cap) for _, node, cap in (*caps, *pins)]
    aggs, stepped = [a["net"] for a in setup["aggs"]], setup["stepped"]
    steps = {}
    for _, own, other_net, other, cap in elements["pairs"]:
        if other is None and other_net in stepped:
            steps.setdefault(other_net, []).append((at(own), cap))
        if other != own:
            capacitors.append((at(own), None if other is None else at(other), cap))
    root = at(elements["root"])
    conductances.append((root, None, 1 / setup["hold"]))
    capacitors += [(at(node), root, cap) for _, node, cap in elements["kept"] if at(node) != root]
    drivers = dict(zip(setup["wired"][1:], map(at, elements["drivers"])))
    conductances += [(node, None, 1 / setup["quiet"][net][0]) for net, node in drivers.items()]
    watch = [at(node) for node in elements["watch"]]

    def assembled(parts):
        rows, columns, values = [], [], []
        for a, b, value in parts:
            for i, j, v in ((a, a, value), (b, b, value), (a, b, -value), (b, a, -value)):
                if i is not None and j is not None:
                    rows.append(i), columns.append(j), values.append(v)
        return coo_matrix((values, (rows, columns)), shape=(len(index), len(index))).tocsc()
    coupled = np.zeros((len(index), len(aggs)), order="F")
    for k, net in enumerate(aggs):
        for node, cap in steps.get(net, ()):
            coupled[node, k] += cap
    return assembled(conductances), assembled(capacitors), [drivers.get(net) for net in aggs], coupled, watch


@functools.cache
def contour(ratio, error):
    """(z, w) for times t in [last / ratio, last]: f(t) = Re sum(w F(z / last) exp(z t / last)) / last."""
    import numpy as np

    def rate(a):
        width = math.acosh(((math.pi - 2 * a) * ratio + 4 * a - math.pi) / ((4 * a - math.pi) * math.sin(a)))
        return (math.pi ** 2 - 2 * math.pi * a) / width, width
    angle = max(np.linspace(math.pi / 4, math.pi / 2, 2002)[1:-1], key=lambda a: rate(a)[0])
    speed, width = rate(angle)
    points = math.ceil(-error / speed)
    step, scale = width / points, (4 * math.pi * angle - math.pi ** 2) / width * points
    u = 1j * (np.arange(points) + 0.5) * step - angle
    return scale * (1 + np.sin(u)), step * scale / math.pi * np.cos(u)


@contextmanager
def _one_thread():
    """BLAS on one thread in the calling thread. The workers of a range each solve their own case, and OpenMP teams of
    every worker on the same CPUs made these small solves more than ten times slower."""
    try:
        openmp = ctypes.CDLL("libgomp.so.1", mode=os.RTLD_NOLOAD | os.RTLD_NOW)
    except OSError:  # this BLAS does not use it
        yield
        return
    threads = openmp.omp_get_max_threads()
    openmp.omp_set_num_threads(1)
    try:
        yield
    finally:
        openmp.omp_set_num_threads(threads)


def responses(setup, elements, count):
    """(table, error): table[k * watched + w] = aggressor k's response at watched node w at `count` times dt apart from the
    start of its edge (the rows glitch_noise._read_screen_wave gives), each the highest value until the next time; error: the largest difference of the two contours where they meet, as a fraction of the aggressor's swing."""
    import numpy as np
    from scipy.sparse.linalg import splu
    with _one_thread():
        return _responses(np, splu, setup, count, *network(setup, elements))


def _responses(np, splu, setup, count, G, C, drivers, coupled, watch):
    aggs, dt = setup["aggs"], setup["dt"]
    tau = np.array([setup["tau"][a["net"]] for a in aggs], dtype=float)
    wired = np.array([k for k, node in enumerate(drivers) if node is not None], dtype=int)
    held = np.array([node for node in drivers if node is not None], dtype=int)
    driven = coupled.astype(complex)
    driven[held, wired] = 1.0
    if count < 3:
        raise ValueError("the linear screen's window is too short")
    earliest = min(EARLIEST * float(tau.min()), dt / 2)
    middle = min(max(round(math.sqrt((count - 1) * dt * earliest) / dt), 1), count - 2)
    dense = np.exp(np.arange(math.log(earliest), math.log(dt / FINE), FINE))
    table, ends = np.zeros((len(aggs) * len(watch), count)), []
    for low, high in ((0, middle), (middle, count - 1)):
        last = high * dt
        times = np.union1d(np.arange(max(low, 1), high + 1) * dt, dense[(dense > low * dt) & (dense < last)])
        points, weights = contour(2.0 ** math.ceil(math.log2(last / times[0])), ERROR)
        values = np.empty((len(aggs) * len(watch), len(points)), dtype=complex)
        for j, s in enumerate(points / last):
            try:
                factors = splu((G + s * C).tocsc(), permc_spec="MMD_AT_PLUS_A", diag_pivot_thresh=0.0,
                               options={"SymmetricMode": True})
            except RuntimeError as exc:  # SuperLU: the matrix is singular (a node without a path to ground)
                raise ValueError(f"the linear screen's network has no solution: {exc}") from exc
            solved = np.concatenate([factors.solve(driven[:, k:k + COLUMNS])
                                     for k in range(0, len(aggs), COLUMNS)], axis=1)
            gain = 1 / (1 + s * tau)  # s x the transform of 1 - exp(-t / tau)
            gain[wired] /= s * solved[held, wired]
            values[:, j] = (solved[watch] * gain).T.reshape(-1)
        values *= weights / last
        waves = np.exp(np.outer(points, times / last))
        found = values.real @ waves.real - values.imag @ waves.imag
        ends.append(found[:, 0 if low else -1])
        interval = np.ceil(times / dt - 1e-9).astype(int)
        first = np.flatnonzero(np.diff(interval, prepend=-1))  # of each interval, which ends at its time of the grid
        at, highest = found[:, np.append(first[1:], len(times)) - 1], np.maximum.reduceat(found, first, axis=1)
        before = np.concatenate([np.zeros((len(at), 1)), at[:, :-1]], axis=1)
        new = slice(1 if low else 0, None)  # the first window has the interval that ends at `middle`
        table[:, interval[first][new] - 1] = np.maximum(before, highest)[:, new]
    table[:, -1] = at[:, -1]
    error = float(np.abs(ends[0] - ends[1]).max())
    if not np.isfinite(table).all() or not error <= AGREE:
        raise ValueError(f"the linear screen's two contours differ by {error:.3g} of the swing")
    table *= np.repeat([float(setup["swing"][a["net"]]) for a in aggs], len(watch))[:, None]
    return table, error
