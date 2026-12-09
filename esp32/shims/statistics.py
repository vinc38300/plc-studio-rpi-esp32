"""Shim `statistics` minimal pour MicroPython (accessible aux PYBLOCK)."""
import math

def mean(d):
    d = list(d)
    return sum(d) / len(d)
fmean = mean

def median(d):
    d = sorted(d); n = len(d)
    if n == 0:
        raise ValueError("no median")
    m = n // 2
    return d[m] if n % 2 else (d[m - 1] + d[m]) / 2

def pvariance(d, mu=None):
    d = list(d)
    mu = mean(d) if mu is None else mu
    return sum((x - mu) ** 2 for x in d) / len(d)

def variance(d, xbar=None):
    d = list(d)
    xbar = mean(d) if xbar is None else xbar
    return sum((x - xbar) ** 2 for x in d) / (len(d) - 1)

def pstdev(d, mu=None):
    return math.sqrt(pvariance(d, mu))

def stdev(d, xbar=None):
    return math.sqrt(variance(d, xbar))
