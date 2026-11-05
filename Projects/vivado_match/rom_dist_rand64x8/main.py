"""Lookup table: each input sample is an address, the output is TABLE[address]."""

import numpy as np

# params.yaml: table, address_bits


def generate(samples, rng):
    address = rng.integers(0, 1 << address_bits, samples)
    address[:len(table)] = np.arange(min(samples, len(table)))[:samples]
    return dict(x=address.astype(float), y=np.asarray(table, dtype=float)[address], ready=np.arange(1, samples + 1))
