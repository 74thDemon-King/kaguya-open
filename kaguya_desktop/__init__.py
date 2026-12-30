"""Kaguya desktop interface: a local, loopback-only view over the unchanged core.

See docs/INTERFACE_ARCHITECTURE.md. This package is the only part of Kaguya
that opens a socket, and only a listening socket on 127.0.0.1.
"""
