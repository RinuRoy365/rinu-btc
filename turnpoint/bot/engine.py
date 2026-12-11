"""Turnpoint forecast engine (Python port of the web app's engine).

Every function mirrors the JavaScript in index.html so the bot and the
website give the same answers for the same candles.
"""
import math
import numpy as np

PI2 = 2 * math.pi
NAN = float("nan")
TFW = {"1h": 0.6, "4h": 1.0, "1d": 1.4}


def isf(v):
    return v is not None and math.isfinite(v)


def sma(a, n):
    r = [NAN] * len(a)
    s = 0.0
    for i, v in enumerate(a):
        s += v
        if i >= n:
            s -= a[i - n]
        if i >= n - 1:
            r[i] = s / n
    return r


def rwin(a, n, std):
    """Rolling mean (std=False) or population std (std=True); NaN if any value is missing."""
    r = [NAN] * len(a)
    for i in range(n - 1, len(a)):
        w = a[i - n + 1:i + 1]
        if not all(isf(v) for v in w):
            continue
        m = sum(w) / n
        r[i] = math.sqrt(max(0.0, sum(v * v for v in w) / n - m * m)) if std else m
    return r


def ema(a, n):
    r = [NAN] * len(a)
    k = 2 / (n + 1)
    e = NAN
    for i, v in enumerate(a):
        if not isf(v):
            continue
        e = e + k * (v - e) if isf(e) else v
        r[i] = e
    return r


def filt(c):
    """Sigma filter: distance from 20-bar average in std units vs last 100 bars, smoothed."""
    m = sma(c, 20)
    x = [math.log(v / m[i]) if isf(m[i]) else NAN for i, v in enumerate(c)]
    mu, sd = rwin(x, 100, False), rwin(x, 100, True)
    z = [(v - mu[i]) / sd[i] if isf(mu[i]) and sd[i] > 0 else NAN for i, v in enumerate(x)]
    return ema(z, 3)


def effr(c, n=20):
    """Kaufman efficiency ratio: 1 = straight trend, 0 = pure chop."""
    r = [NAN] * len(c)
    for i in range(n, len(c)):
        s = sum(abs(c[k] - c[k - 1]) for k in range(i - n + 1, i + 1))
        r[i] = abs(c[i] - c[i - n]) / s if s > 0 else 0.0
    return r


def strend(d, n=10, m=3):
    """ATR trailing line (Supertrend style)."""
    h, l, c = d["h"], d["l"], d["c"]
    N = len(c)
    atr, fu, fd, dr, tr = [0.0] * N, [0.0] * N, [0.0] * N, [1] * N, [0.0] * N
    for i in range(N):
        t = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) if i else h[i] - l[i]
        atr[i] = atr[i - 1] + (t - atr[i - 1]) / n if i else t
        mid = (h[i] + l[i]) / 2
        up, dn = mid - m * atr[i], mid + m * atr[i]
        if i == 0:
            fu[0], fd[0], dr[0] = up, dn, 1
        else:
            fu[i] = max(up, fu[i - 1]) if c[i - 1] > fu[i - 1] else up
            fd[i] = min(dn, fd[i - 1]) if c[i - 1] < fd[i - 1] else dn
            if dr[i - 1] == -1 and c[i] > fd[i - 1]:
                dr[i] = 1
            elif dr[i - 1] == 1 and c[i] < fu[i - 1]:
                dr[i] = -1
            else:
                dr[i] = dr[i - 1]
        tr[i] = fu[i] if dr[i] == 1 else fd[i]
    return {"atr": atr, "dir": dr, "tr": tr}


_HANN = {}


def cyc(c, end, W, F):
    """Detrend the last W log prices, find the 3 strongest cycles, fit them and project F bars ahead."""
    y = np.log(np.asarray(c[end - W + 1:end + 1], dtype=float))
    i = np.arange(W)
    xm = (W - 1) / 2
    b = float(np.sum((i - xm) * (y - y.mean())) / np.sum((i - xm) ** 2))
    a = float(y.mean() - b * xm)
    r = y - (a + b * i)
    w = _HANN.setdefault(W, 0.5 - 0.5 * np.cos(PI2 * i / (W - 1)))
    Ps = []
    P = 8.0
    while P <= W / 2:
        Ps.append(P)
        P *= 1.03
    Ps = np.array(Ps)
    ph = PI2 * np.outer(1 / Ps, i)
    v = w * r
    pw = (np.cos(ph) @ v) ** 2 + (np.sin(ph) @ v) ** 2
    pk = [j for j in range(1, len(Ps) - 1) if pw[j] > pw[j - 1] and pw[j] >= pw[j + 1]]
    pk.sort(key=lambda j: -pw[j])
    per = []
    for j in pk:
        if all(max(p, Ps[j]) / min(p, Ps[j]) >= 1.3 for p in per):
            per.append(float(Ps[j]))
        if len(per) == 3:
            break
    if not per:
        return None

    def bas(ix):
        ix = np.asarray(ix, dtype=float)
        cols = []
        for p in per:
            cols += [np.cos(PI2 * ix / p), np.sin(PI2 * ix / p)]
        return np.stack(cols, axis=-1)

    X = bas(i)
    A = X.T @ X
    if abs(np.linalg.det(A)) < 1e-24:
        return None
    co = np.linalg.solve(A, X.T @ r)
    fit = X @ co
    st = float(np.sum(r ** 2))
    R2 = 1 - float(np.sum((r - fit) ** 2)) / st if st > 0 else 0.0
    gf = bas(np.arange(W - 1, W + F)) @ co
    path = [c[end] * math.exp(gf[k] - gf[0] + 0.5 * b * k) for k in range(F + 1)]
    turns = []
    for k in range(1, F):
        if path[k] < path[k - 1] and path[k] <= path[k + 1]:
            turns.append({"k": k, "type": "low"})
        elif path[k] > path[k - 1] and path[k] >= path[k + 1]:
            turns.append({"k": k, "type": "high"})
    return {"per": per, "R2": R2, "path": path, "turns": turns, "rising": path[1] > path[0], "slope": b}


def backtest(c, W, F, Hm, step=6):
    """Re-run the cycle model at past points; score its first turn call and its 1-month direction."""
    N = len(c)
    hit = n = up = mh = mn = mu = 0
    end = N - 2
    while end >= W - 1:
        cy = cyc(c, end, W, F)
        if cy and end + Hm < N:
            pr, ac = cy["path"][Hm] > c[end], c[end + Hm] > c[end]
            mn += 1
            mu += ac
            mh += pr == ac
        if cy and cy["turns"]:
            t = cy["turns"][0]
            at = end + t["k"]
            H = max(3, round(cy["per"][0] / 4))
            if at + H < N:
                rise = c[at + H] > c[at]
                up += rise
                n += 1
                hit += (t["type"] == "low") == rise
        end -= step
    r = {"n": n, "hit": hit / n, "base": max(up, n - up) / n} if n else {"n": 0, "hit": NAN, "base": NAN}
    r.update(mn=mn, mhit=mh / mn if mn else NAN, mbase=max(mu, mn - mu) / mn if mn else NAN)
    return r


MONTH_MS = 30 * 86_400_000


def analyse(d, full=True, ms=86_400_000):
    c = d["c"]
    N = len(c)
    st = strend(d)
    if not full:
        return {"N": N, "st": st, "dir": st["dir"][-1]}
    W = min(256, int(N * 0.6))
    Hm = math.ceil(MONTH_MS / ms)
    F = max(round(W / 3), Hm + 1)
    z, e = filt(c), effr(c)
    cy = cyc(c, N - 1, W, F)
    bt = backtest(c, W, F, Hm)
    zi, ei = z[-1], e[-1]
    trl = 0 if ei < 0.2 else st["dir"][-1]
    f = math.tanh(zi) if isf(zi) else 0.0
    q = min(1.0, max(0.0, cy["R2"]) * 2) if cy else 0.0
    cv = (1 if cy["rising"] else -1) * q if cy else 0.0
    score = (1.3 * f + trl + cv) / 3.3
    ap = [a / c[i] for i, a in enumerate(st["atr"])]
    win = ap[-200:]
    pct = sum(1 for v in win if v <= ap[-1]) / len(win)
    lr = [math.log(c[i] / c[i - 1]) for i in range(max(1, N - 60), N)]
    vm = math.sqrt(sum(v * v for v in lr) / len(lr)) if len(lr) > 2 else 0.0
    mo = None
    if cy:
        p = cy["path"][Hm]
        mo = {"p": p, "t": d["t"][-1] + Hm * ms, "lo": p * math.exp(-vm * math.sqrt(Hm)), "hi": p * math.exp(vm * math.sqrt(Hm))}
    return {
        "N": N, "W": W, "F": F, "Hm": Hm, "mo": mo, "z": z, "e": e, "st": st, "cy": cy, "bt": bt,
        "zi": zi, "ei": ei, "trl": trl, "score": score, "dir": st["dir"][-1],
        "risk": "High" if pct > 0.8 else "Low" if pct < 0.3 else "Normal",
        "regime": "Trending" if ei > 0.35 else "Ranging" if ei < 0.2 else "Transitional",
    }


def sign(v):
    return (v > 0) - (v < 0)


def combine(A, wk, sel):
    ks = [k for k in TFW if k in A]
    w = sum(TFW[k] for k in ks)
    comp = sum(TFW[k] * A[k]["score"] for k in ks) / w if w else 0.0
    sg = sign(comp)
    agree = len(ks) > 1 and all(sign(A[k]["score"]) == sg for k in ks)
    g = 2 if agree and abs(comp) >= 0.45 else 1 if abs(comp) >= 0.2 else 0
    why = []
    if wk and sg and wk["dir"] != sg and g > 0:
        g -= 1
        why.append("the weekly trend points the other way")
    a = A.get(sel)
    if a and isf(a["zi"]) and abs(a["zi"]) > 2 and g > 0:
        g -= 1
        why.append("price is stretched beyond 2σ")
    if a and a["bt"]["n"] and a["bt"]["hit"] <= a["bt"]["base"] + 0.03 and g > 0:
        g -= 1
        why.append("past turn calls on this chart have not beaten chance")
    return {
        "comp": comp, "g": g, "grade": ["Increased uncertainty", "Moderate", "High"][g],
        "bias": "Bullish" if comp > 0.2 else "Bearish" if comp < -0.2 else "Neutral",
        "why": why, "agree": agree,
    }


def bar_events(a, i):
    """Signals that fired on bar i (same rules as the website's Recent signals list)."""
    z, dr, out = a["z"], a["st"]["dir"], []
    p, q = z[i - 1], z[i]
    if isf(p) and isf(q):
        if p < 2 <= q:
            out.append("Entered upper 2σ zone")
        if p > -2 >= q:
            out.append("Entered lower 2σ zone")
        if p >= 2 > q:
            out.append("Left upper 2σ zone")
        if p <= -2 < q:
            out.append("Left lower 2σ zone")
        if p < 0 <= q:
            out.append("σ filter crossed centre upwards")
        if p > 0 >= q:
            out.append("σ filter crossed centre downwards")
    if dr[i] != dr[i - 1]:
        out.append("Trail turned up 🟢" if dr[i] == 1 else "Trail turned down 🔴")
    return out
