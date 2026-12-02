"""NAIF SPK type 21 extended difference lines in TDB seconds and km.

The position recurrence follows NAIF's SPKE21. The enclosure uses the same
operation order with outward-rounded bounds on intermediates. Source:
https://naif.jpl.nasa.gov/pub/naif/toolkit_docs/C/req/spk.html#Type%2021
"""
import math

import numpy as np


def _up(value):
    return math.nextafter(value, math.inf)


def _down(value):
    return math.nextafter(value, -math.inf)


class _Line:
    def __init__(self, words, dimension):
        if not np.isfinite(words).all():
            raise ValueError('nonfinite SPK type 21 difference line')
        maximum, *orders = map(int, words[-4:])
        if (list(words[-4:]) != [maximum, *orders] or not 3 <= maximum <= dimension + 1
                or min(orders) < 1 or max(orders) != maximum - 1):
            raise ValueError('invalid SPK type 21 integration order')
        self.epoch = float(words[0])
        self.steps = tuple(map(float, words[1:maximum-1]))
        if 0. in self.steps:
            raise ValueError('zero SPK type 21 integration step')
        self.state = tuple(map(float, words[dimension+1:dimension+7]))
        table = words[dimension+7:-4].reshape(3, dimension)
        self.differences = [tuple(map(float, row[:order])) for row, order in zip(table, orders)]
        self.reciprocals = [1. / n for n in range(1, maximum + 1)]

    def _weights(self, factors, *, bound=False):
        weights = self.reciprocals.copy()
        for stage, offset in enumerate(range(len(weights) - 2, 0, -1), 1):
            for index, (forward, backward) in enumerate(factors[:stage]):
                word = offset + index + 1
                a, b = forward * weights[word-1], backward * weights[word]
                weights[word] = _up(_up(a) + _up(b)) if bound else a - b
        # The recurrence starts at offset maximum - 1 in the one-based NAIF
        # algorithm, computes through offset 2, and uses weights j+1 for xyz.
        return weights[1:]

    def position_km(self, et):
        delta = et - self.epoch
        factors, displaced = [], delta
        for step in self.steps:
            factors.append((displaced / step, delta / step))
            displaced = delta + step
        weights = self._weights(factors)
        position = []
        for axis, differences in enumerate(self.differences):
            total = 0.
            for coefficient, weight in reversed(tuple(zip(differences, weights))):
                total += coefficient * weight
            origin, velocity = self.state[2*axis:2*axis+2]
            position.append(origin + delta * (velocity + delta * total))
        return position

    def bounds(self, start, stop):
        left, right = _down(start - self.epoch), _up(stop - self.epoch)
        radius = max(abs(left), abs(right))
        factors, shifted = [], radius
        for step in self.steps:
            factors.append((_up(shifted / abs(step)), _up(radius / abs(step))))
            shifted = _up(max(abs(left + step), abs(right + step)))
        weights = self._weights(factors, bound=True)
        lower, upper = [], []
        for axis, differences in enumerate(self.differences):
            total = 0.
            for coefficient, weight in reversed(tuple(zip(differences, weights))):
                total = _up(total + _up(abs(coefficient) * weight))
            origin, velocity = self.state[2*axis:2*axis+2]
            correction = _up(radius * total)
            vmin, vmax = _down(velocity - correction), _up(velocity + correction)
            products = left * vmin, left * vmax, right * vmin, right * vmax
            lower.append(_down(origin + _down(min(products))))
            upper.append(_up(origin + _up(max(products))))
        if not all(map(math.isfinite, lower + upper)):
            raise ValueError('nonfinite SPK type 21 difference line enclosure')
        return lower, upper


class DifferenceLines:
    """Validate the directory, evaluate one line, or enclose a batch of intervals."""

    def __init__(self, segment):
        raw_dimension, raw_count = segment.daf.read_array(segment.end_i - 1, segment.end_i)
        if not (math.isfinite(raw_dimension) and math.isfinite(raw_count)):
            raise ValueError('invalid SPK type 21 segment directory')
        self.dimension, count = int(raw_dimension), int(raw_count)
        self.width = 4 * self.dimension + 11
        epoch_start = segment.start_i + self.width * count
        if (self.dimension != raw_dimension or count != raw_count or count < 1
                or not 2 <= self.dimension <= 25
                or epoch_start + count + count // 100 + 1 != segment.end_i):
            raise ValueError('invalid SPK type 21 segment directory')
        self.segment = segment
        self.epochs = segment.daf.read_array(epoch_start, epoch_start + count - 1)
        directory = segment.daf.read_array(epoch_start + count, segment.end_i - 2)
        if (not np.isfinite(self.epochs).all() or not np.all(self.epochs[1:] > self.epochs[:-1])
                or not np.array_equal(directory, self.epochs[99::100])
                or self.epochs[0] < segment.start_second or self.epochs[-1] < segment.end_second):
            raise ValueError('invalid SPK type 21 record coverage')

    def _line(self, index):
        word = self.segment.start_i + int(index) * self.width
        return _Line(self.segment.daf.read_array(word, word + self.width - 1), self.dimension)

    def position_km(self, et):
        return self._line(self.epochs.searchsorted(et)).position_km(et)

    def bounds(self, lower, upper):
        first = self.epochs.searchsorted(lower, side='left')
        last = self.epochs.searchsorted(upper, side='right').clip(max=len(self.epochs)-1)
        base, stop = int(first.min()), int(last.max()) + 1
        records = np.empty((stop - base, 2, 3), dtype=np.float64)
        for index in range(base, stop):
            start = self.epochs[index-1] if index else self.segment.start_second
            end = min(self.segment.end_second, self.epochs[index])
            records[index-base] = self._line(index).bounds(start, end)
        return np.array([(records[a-base:b-base+1, 0].min(axis=0),
                          records[a-base:b-base+1, 1].max(axis=0)) for a, b in zip(first, last)])
