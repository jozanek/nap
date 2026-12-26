"""Swift packages.

A SwiftPM build folder holds the full path of its worktree in many files, and swift-driver
compares the arguments of each module with a saved hash. So `restore` replaces the path and
fixes the hashes. See docs/design.md.
"""
