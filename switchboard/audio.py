"""Audio format conversion, in pure Python (no audioop, which Python 3.13 removed).

The call engine speaks 8 kHz G.711 mu-law (what phone lines and our browser
client use). Gemini Live wants 16-bit PCM in (16 kHz recommended) and sends
16-bit PCM out at 24 kHz. These helpers convert between them, carrying any
partial samples across chunk boundaries so nothing clicks or drifts.
"""
from __future__ import annotations

import math
import sys
from array import array

_BIG_ENDIAN = sys.byteorder == "big"


def _mulaw_decode_one(u: int) -> int:
    u = ~u & 0xFF
    sign, exponent, mantissa = u & 0x80, (u >> 4) & 0x07, u & 0x0F
    sample = (((mantissa << 3) + 0x84) << exponent) - 0x84
    return -sample if sign else sample


def _mulaw_encode_one(sample: int) -> int:
    sign = 0x80 if sample < 0 else 0
    if sign:
        sample = -sample
    sample = min(sample, 32635) + 0x84
    exponent = 7
    mask = 0x4000
    while exponent > 0 and not (sample & mask):
        exponent -= 1
        mask >>= 1
    mantissa = (sample >> (exponent + 3)) & 0x0F
    return ~(sign | (exponent << 4) | mantissa) & 0xFF


MULAW_TO_PCM = [_mulaw_decode_one(u) for u in range(256)]
# Encoding table indexed by (sample + 32768): 64 KB, built once.
_PCM_TO_MULAW = bytes(_mulaw_encode_one(s - 32768) for s in range(65536))
MULAW_SILENCE = 0xFF


def _to_le_bytes(samples: array) -> bytes:
    if _BIG_ENDIAN:
        samples = array("h", samples)
        samples.byteswap()
    return samples.tobytes()


def _from_le_bytes(data: bytes) -> array:
    samples = array("h")
    samples.frombytes(data)
    if _BIG_ENDIAN:
        samples.byteswap()
    return samples


def mulaw_to_pcm16(data: bytes) -> array:
    return array("h", (MULAW_TO_PCM[b] for b in data))


def pcm16_to_mulaw(samples) -> bytes:
    return bytes(_PCM_TO_MULAW[s + 32768] for s in samples)


def rms(samples) -> float:
    """Loudness of a frame, 0.0 to 1.0."""
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples)) / 32768.0


class MulawToPcm16k:
    """8 kHz mu-law -> 16 kHz 16-bit little-endian PCM (linear interpolation, continuous across chunks)."""

    def __init__(self):
        self._last = 0

    def convert(self, mulaw: bytes) -> tuple[bytes, float]:
        """Returns (pcm bytes, rms of the input)."""
        src = mulaw_to_pcm16(mulaw)
        out = array("h", bytes(4 * len(src)))
        prev = self._last
        for i, s in enumerate(src):
            out[2 * i] = (prev + s) // 2
            out[2 * i + 1] = s
            prev = s
        if src:
            self._last = src[-1]
        return _to_le_bytes(out), rms(src)


class Pcm24kToMulaw:
    """24 kHz 16-bit little-endian PCM -> 8 kHz mu-law (average of 3 samples as a simple low-pass)."""

    def __init__(self):
        self._carry = b""             # leftover bytes (half a sample, or < 3 samples)

    def convert(self, pcm: bytes) -> bytes:
        data = self._carry + pcm
        usable = (len(data) // 6) * 6     # whole groups of 3 samples (2 bytes each)
        self._carry = data[usable:]
        samples = _from_le_bytes(data[:usable])
        out = bytearray(len(samples) // 3)
        table = _PCM_TO_MULAW
        for i in range(len(out)):
            j = 3 * i
            avg = (samples[j] + samples[j + 1] + samples[j + 2]) // 3
            out[i] = table[avg + 32768]
        return bytes(out)

    def reset(self) -> None:
        self._carry = b""
