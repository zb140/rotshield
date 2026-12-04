# RotShield Unraid API Extension

Optional Unraid-specific companion to RotShield that exposes scan
status and persistent per-disk results through Unraid's GraphQL API.

RotShield itself does not depend on this extension. Building or
running the core plugin does not require Node.js or npm.

## Build

The build uses an independently authored declaration for the small
portion of `@unraid/shared` used by this extension. No local Unraid
package is needed to build. Run:

    npm ci
    npm run build
    npm pack

The resulting extension package contains the compiled extension,
not its development dependencies or ambient build declarations. Runtime
dependencies, including `@unraid/shared`, are provided by the Unraid
API host. The shared peer is marked optional to prevent npm from trying
to install it during a standalone build; it remains required at runtime.

## Validation

The recovered v0.2.0 source was rebuilt on 2026-12-03.
Both generated files (index.js and index.d.ts) matched the original
v0.2.0 package byte-for-byte.

Version 0.2.0 has been observed working with Unraid 7.3.3 and
Unraid API 4.37.5. Compatibility with other versions is not established.

## Scope

This component is specific to Unraid and is intentionally separated
from the core RotShield implementation. Nonraid installations do
not require it.

Installation and registration persistence are currently handled
separately from the core plugin.
