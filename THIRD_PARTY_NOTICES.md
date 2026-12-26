# Third-party notices

## nap/swift/data/swift-driver-options.json

This file is derived from `Sources/SwiftOptions/Options.swift` in the
[swift-driver](https://github.com/swiftlang/swift-driver) project, branch
`release/6.3`. That file is itself generated from `include/swift/Option/Options.td`
in the Swift compiler.

The source file carries this notice:

    Copyright (c) 2014 - 2019 Apple Inc. and the Swift project authors
    Licensed under Apache License v2.0 with Runtime Library Exception
    See https://swift.org/LICENSE.txt for license information
    See https://swift.org/CONTRIBUTORS.txt for the list of Swift project authors

**Changes we made:** we converted the table of command-line options from Swift
source code to JSON. For every option we kept only its spelling, its kind,
its attribute names and the number of arguments. We deleted the help texts,
the groups and the aliases. The command `nap gen-options` makes the file
again from a copy of `Options.swift`.

The Apache License 2.0 applies to this file. The full text, with the Runtime
Library Exception, is in `licenses/Apache-2.0.txt`.

The rest of this repository is under the licence in `LICENSE`.
