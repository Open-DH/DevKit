# Contributing

- Run `python3 tests/run.py --strict` and, with the SDK installed, `python3 tests/run.py --sdk --strict`.
- For a change to `qemu/`, `opendh_kit/` or an emulator command, also run
  `./genesisctl emulator test --suite all` with your own images and give the counts in the pull request.
- Programs in `qemu/guest/` run on the guest's Python 2.6: ASCII, no `f""` strings.
- C is gnu99 for GCC 4.6 and must compile with `-Wall -Wextra -Werror`.
- Python uses the standard library only.
- Never commit firmware, files from it, disk images, snapshots, screenshots of the factory
  interface or diagnostic bundles.
- The emulator must stay local: no network device in the guest, no sockets other than Unix sockets,
  and no code that talks to a vehicle.

## How a change gets in

This GitHub repository is the source of truth. Fork it, work on a branch, and open a pull request
against `main`. Pull requests are reviewed and merged here, and your commits keep your name.
