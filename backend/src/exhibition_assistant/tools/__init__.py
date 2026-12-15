"""Read-only lookup tools: the registry, the code check, the executors and their calculations.

The model only suggests a tool call. Code checks it (design checkpoint ③) and runs it with the
venues from the login (④); results hold safe fields only, plus calculations done in code
(ADR-0015).
"""
