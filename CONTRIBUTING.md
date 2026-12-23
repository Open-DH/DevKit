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

## License of your contribution

You keep the copyright in your work. By contributing you license it under the license of the file
you change, or the one the [README](README.md#license-and-names) gives for new files of that kind.
Where a file offers a choice, as the App Kit does, you license it under both.
New source files start with the two `SPDX` lines that the other files have.
There is no contributor license agreement.

**Sign off every commit** with `git commit -s`. It adds a line with your name and address:

    Signed-off-by: Your Name <you@example.com>

With it you agree to the [Developer Certificate of Origin 1.1](DCO.txt): you wrote the change, or
have the right to submit it under that license. A pseudonym and a GitHub no-reply address are fine.
The line stays in the history. Forgot it? `git commit --amend -s`, or `git rebase --signoff main` for
several commits.

**Say in the pull request where it came from:**

- *Copied or adapted code or text:* the source, its author and its license. GPL and AGPL code, and
  code without a license, cannot be accepted. Add permissive material to
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- *AI tools:* that you used one, and for which parts. You sign off on the result like your own work.
- *Interface information* (message numbers, device names, layouts): how you learned it, for example
  "measured in a car", "seen in the emulator" or "read in the factory program". Describe it in your
  own words, and leave out decompiled code.
- *Confidential material:* do not send anything you hold under a confidentiality agreement, such as
  Apple's MFi Program.

If something that should not be here got in, write to security@opendh.dev instead of opening an issue.
