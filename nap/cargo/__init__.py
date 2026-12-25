"""Cargo projects.

A cargo build folder needs no patches. cargo itself accepts it in another place,
except for the packages of the repository. So `restore` leaves these packages out,
and cargo compiles them again. See "Cargo projects" in docs/design.md.
"""
