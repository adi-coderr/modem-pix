"""Reed-Solomon forward error correction over GF(256).

A frame's bytes are sent as Reed-Solomon codewords: ``nsym`` parity bytes let the
receiver repair up to ``nsym // 2`` wrong bytes anywhere in the codeword, or up to
``nsym`` bytes it already suspects ("erasures"), or a mix (2*errors + erasures <=
nsym). Without this, one wrong bit anywhere loses the whole packet.

The receiver knows how confident it was about every symbol, so it can point at the
bytes most likely to be wrong. :func:`decode` first tries plain error correction;
if that fails it retries with the least confident bytes marked as erasures
(generalised minimum distance decoding), and accepts a result only if the caller's
``check`` (the packet CRC) agrees.

Field: primitive polynomial x^8+x^4+x^3+x^2+1 (0x11D), generator 2, first
consecutive root 2^0. Codewords are message bytes followed by parity bytes
(systematic), at most 255 bytes long. ``public/modem/fec.js`` is a byte-exact port.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

PRIMITIVE = 0x11D
MAX_CODEWORD = 255

_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= PRIMITIVE
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


class FECError(ValueError):
    """Too many errors to correct."""


# ------------------------------------------------------------------ field / polys


def _mul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _div(a: int, b: int) -> int:
    if b == 0:
        raise ZeroDivisionError
    return 0 if a == 0 else _EXP[(_LOG[a] + 255 - _LOG[b]) % 255]


def _pow2(n: int) -> int:
    return _EXP[n % 255]


def _poly_scale(p: list[int], x: int) -> list[int]:
    return [_mul(c, x) for c in p]


def _poly_add(p: list[int], q: list[int]) -> list[int]:
    r = [0] * max(len(p), len(q))
    for i, c in enumerate(p):
        r[i + len(r) - len(p)] = c
    for i, c in enumerate(q):
        r[i + len(r) - len(q)] ^= c
    return r


def _poly_mul(p: list[int], q: list[int]) -> list[int]:
    r = [0] * (len(p) + len(q) - 1)
    for j, b in enumerate(q):
        if b:
            for i, a in enumerate(p):
                r[i + j] ^= _mul(a, b)
    return r


def _poly_eval(p: Sequence[int], x: int) -> int:
    y = p[0]
    for c in p[1:]:
        y = _mul(y, x) ^ c
    return y


_GENERATORS: dict[int, list[int]] = {}


def _generator(nsym: int) -> list[int]:
    if nsym not in _GENERATORS:
        g = [1]
        for i in range(nsym):
            g = _poly_mul(g, [1, _pow2(i)])
        _GENERATORS[nsym] = g
    return _GENERATORS[nsym]


# --------------------------------------------------------------------- encode


def encode(message: bytes, nsym: int) -> bytes:
    """Return ``message + parity`` (``nsym`` parity bytes)."""
    if nsym < 2 or len(message) + nsym > MAX_CODEWORD:
        raise ValueError(f"codeword of {len(message)}+{nsym} bytes is not allowed")
    gen = _generator(nsym)
    out = list(message) + [0] * nsym
    for i in range(len(message)):
        coef = out[i]
        if coef:
            for j in range(1, len(gen)):
                out[i + j] ^= _mul(gen[j], coef)
    return bytes(message) + bytes(out[len(message):])


# --------------------------------------------------------------------- decode


def _syndromes(msg: list[int], nsym: int) -> list[int]:
    return [_poly_eval(msg, _pow2(i)) for i in range(nsym)]


def _forney_syndromes(synd: list[int], erasures: list[int], n: int) -> list[int]:
    fsynd = list(synd)
    for p in erasures:
        x = _pow2(n - 1 - p)
        for j in range(len(fsynd) - 1):
            fsynd[j] = _mul(fsynd[j], x) ^ fsynd[j + 1]
    return fsynd


def _error_locator(synd: list[int], nsym: int, erase_count: int) -> list[int]:
    """Berlekamp-Massey on the (Forney) syndromes."""
    err_loc, old_loc = [1], [1]
    for i in range(nsym - erase_count):
        delta = synd[i]
        for j in range(1, len(err_loc)):
            delta ^= _mul(err_loc[-(j + 1)], synd[i - j])
        old_loc = old_loc + [0]
        if delta:
            if len(old_loc) > len(err_loc):
                new_loc = _poly_scale(old_loc, delta)
                old_loc = _poly_scale(err_loc, _div(1, delta))
                err_loc = new_loc
            err_loc = _poly_add(err_loc, _poly_scale(old_loc, delta))
    while err_loc and err_loc[0] == 0:
        err_loc = err_loc[1:]
    if (len(err_loc) - 1) * 2 + erase_count > nsym:
        raise FECError("too many errors")
    return err_loc


def _find_errors(err_loc: list[int], n: int) -> list[int]:
    """Chien search: positions (indexes into the codeword) of the errors."""
    rev = err_loc[::-1]
    pos = [n - 1 - i for i in range(n) if _poly_eval(rev, _pow2(i)) == 0]
    if len(pos) != len(err_loc) - 1:
        raise FECError("error locator does not match the codeword")
    return pos


def _correct_errata(msg: list[int], synd: list[int], positions: list[int]) -> list[int]:
    """Forney algorithm: compute and apply the error values at known positions."""
    n = len(msg)
    coef_pos = [n - 1 - p for p in positions]
    loc = [1]
    for c in coef_pos:
        loc = _poly_mul(loc, [_pow2(c), 1])
    # Error evaluator Omega(x) = S(x) * Lambda(x) mod x^e (e = number of errata),
    # coefficients highest degree first.
    prod = _poly_mul(synd[::-1], loc)
    evaluator = prod[len(prod) - (len(loc) - 1):]
    xs = [_pow2(c) for c in coef_pos]
    out = list(msg)
    for i, xi in enumerate(xs):
        xi_inv = _div(1, xi)
        denom = 1
        for j, xj in enumerate(xs):
            if j != i:
                denom = _mul(denom, 1 ^ _mul(xi_inv, xj))
        if denom == 0:
            raise FECError("could not compute error value")
        y = _poly_eval(evaluator, xi_inv)
        out[positions[i]] ^= _div(y, denom)
    return out


def correct(codeword: bytes, nsym: int, erasures: Sequence[int] = ()) -> tuple[bytes, int]:
    """Correct ``codeword`` in place of errors/erasures.

    Returns (message bytes, number of bytes changed). Raises :class:`FECError` if
    the codeword cannot be repaired.
    """
    msg = list(codeword)
    n = len(msg)
    erasures = sorted(set(erasures))
    if len(erasures) > nsym:
        raise FECError("too many erasures")
    synd = _syndromes(msg, nsym)
    if not any(synd):
        return bytes(msg[:-nsym]), 0
    fsynd = _forney_syndromes(synd, erasures, n)
    err_loc = _error_locator(fsynd, nsym, len(erasures))
    errors = _find_errors(err_loc, n)
    positions = erasures + [p for p in errors if p not in erasures]
    fixed = _correct_errata(msg, synd, positions)
    if any(_syndromes(fixed, nsym)):
        raise FECError("correction failed")
    changed = sum(a != b for a, b in zip(fixed, msg))
    return bytes(fixed[:-nsym]), changed


def decode(
    codeword: bytes,
    nsym: int,
    reliability: Sequence[float] | None = None,
    check: Callable[[bytes], bool] | None = None,
) -> tuple[bytes, int]:
    """Repair a codeword, using per-byte reliability (higher = more trustworthy).

    Tries errors-only first, then erases the 2, 4, ... least reliable bytes.
    ``check`` (e.g. a CRC test) must accept the result, which guards against the
    rare wrong "correction". Returns (message, bytes corrected).
    """
    attempts: list[list[int]] = [[]]
    if reliability is not None:
        order = sorted(range(len(codeword)), key=lambda i: reliability[i])
        attempts += [order[:k] for k in range(2, nsym + 1, 2)]
    for erasures in attempts:
        try:
            message, changed = correct(codeword, nsym, erasures)
        except FECError:
            continue
        if check is None or check(message):
            return message, changed
    raise FECError("uncorrectable")
