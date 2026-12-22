# The compiler (SDK)

The head unit runs 32-bit x86 programs against glibc 2.15. A current compiler's output does not
start there, so the DevKit uses the toolchain of a distribution from the same time: GCC 4.6.3 and
the libraries and headers of Ubuntu 12.04.

```sh
./genesisctl sdk setup        # download, verify, unpack, try
./genesisctl sdk status
```

`setup` downloads 86 packages (42 MB) from Ubuntu's archive to your computer. Every file must
have the SHA-256 in `sdk/sdk.lock.json`, which comes from Ubuntu's signed release index. Nothing
is installed system-wide and nothing in the packages is run as a script. The result is in
`~/.local/share/opendh-sdk/`; set `OPENDH_SDK` to use another directory. It can be moved.

Offline: copy the packages from `~/.local/share/opendh-sdk/packages` and use
`sdk setup --from DIR`.

## Does a program fit?

```sh
./genesisctl sdk check opendh_apps/hello/out/hello
./genesisctl sdk check opendh_apps/hello/out/hello --rootfs "$OPENDH_QEMU_ASSETS/usa-sop-10.031/rootfs.raw"
```

The first form checks the processor type, the loader, the libraries and the glibc version. The
second also looks up every symbol the program needs in your own image, read-only.

## From another build system

```sh
eval "$(./genesisctl sdk env)"
```

| Variable | |
|---|---|
| `OPENDH_CC` | the C compiler; it already knows its target and sysroot |
| `OPENDH_SYSROOT` | headers and libraries, if a tool must be told |
| `OPENDH_SDK` | the SDK directory |

```sh
"$OPENDH_CC" -std=gnu99 -O2 -march=atom -o app main.c -lX11
```

- C only. There is no C++ compiler in this version.
- The headers are Ubuntu's, not the vendor's, so an interface that only the vendor's version has is
  missing. `sdk check` lists the libraries known to be on the unit.
- With `-std=c99`, define `_GNU_SOURCE` before including `alsa/asoundlib.h`; without it the header
  redefines `struct timeval`. `-std=gnu99` is the simpler choice.
