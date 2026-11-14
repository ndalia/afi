"""Durable operation lifecycle, retry classification, and dispatch preflight.

These modules are pure: they decide what may happen to an operation and never
perform I/O. Storage claims and connector calls live behind their own ports.
"""
