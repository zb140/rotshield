# RotShield Unraid API Extension

Optional Unraid-specific companion to RotShield that exposes scan
status and persistent per-disk results through Unraid's GraphQL API.

RotShield itself does not depend on this extension. Building or
running the core plugin does not require Node.js or npm.

## Build

The build requires a local copy of `unraid-shared-4.25.3.tgz`,
obtained from an Unraid API installation. This dependency is
intentionally excluded from version control and is not redistributed
by this project.

Place the tarball alongside package.json, then run:

    npm ci
    npm run build
    npm pack

The project-local .npmrc enables legacy peer dependency resolution
because the pinned Unraid shared package and NestJS GraphQL development
dependencies have conflicting peer dependency requirements.

The resulting extension package contains the compiled extension,
not its development dependencies. Runtime dependencies are provided
by the Unraid API host.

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
