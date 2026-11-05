"""Single-error-correct, double-error-detect (SECDED) code.

Check bit j of a DATA_BITS-wide word is the parity (XOR) of the data bits
selected by CHECK_MASKS[j].

  encoder: input = data word; output = (data word, check bits)
  decoder: input = (received data, received check bits); the syndrome is the
           check bits recomputed from the received data XOR the received
           check bits.
             syndrome 0                      -> no error
             syndrome == the column of one   -> single error: that bit is
             data bit or one check bit          flipped back (if it is a data
                                                bit), sbit_err = 1
             any other syndrome              -> double error: data passed
                                                unchanged, dbit_err = 1
           output = (corrected data, sbit_err, dbit_err)
The column of data bit i is the set of check bits whose mask includes i; the
column of check bit j is just bit j.
"""

import numpy as np

# params.yaml: mode (encoder | decoder), data_bits, check_bits, check_masks


def checks(word):
    return sum((bin(word & m).count("1") & 1) << j for j, m in enumerate(check_masks))


def generate(samples, rng):
    data = [int(v) for v in rng.integers(0, 1 << data_bits, samples, dtype=np.uint64)]
    data[:data_bits] = [1 << i for i in range(data_bits)][:samples]          # every column once
    if mode == "encoder":
        y = [(d, checks(d)) for d in data]
        return dict(x=np.array(data, dtype=float), y=np.array(y, dtype=float), ready=np.arange(1, samples + 1))
    total = data_bits + check_bits
    columns = [checks(1 << i) for i in range(data_bits)] + [1 << j for j in range(check_bits)]
    x, y = [], []
    for n, d in enumerate(data):
        c = checks(d)
        errors = rng.choice(total, size=n % 3, replace=False)      # 0, 1 or 2 flipped bits
        rd, rc = d, c
        for e in errors:
            if e < data_bits:
                rd ^= 1 << int(e)
            else:
                rc ^= 1 << int(e - data_bits)
        syndrome = checks(rd) ^ rc
        if syndrome == 0:
            y.append((rd, 0, 0))
        elif syndrome in columns:
            bit = columns.index(syndrome)
            y.append((rd ^ (1 << bit) if bit < data_bits else rd, 1, 0))
        else:
            y.append((rd, 0, 1))
        x.append((rd, rc))
    return dict(x=np.array(x, dtype=float), y=np.array(y, dtype=float), ready=np.arange(1, samples + 1))
