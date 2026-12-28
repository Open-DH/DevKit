# @NAME@

OpenDH native app · @ID@

From this folder, with the standalone DevKit on PATH, run these commands.

    genesisctl app doctor
    genesisctl app build
    genesisctl app run
    genesisctl app test
    genesisctl app package

See docs/external-apps.md in the DevKit for one-time SDK and disposable emulator setup. Edit src/main.c to change the tables or draw function. Turn to change the selected conversion or touch its tab. Push or tap Back to leave. Keep tests/ui.py in sync with screen changes. The public suite interface is documented in docs/suites.md.

Edit app.manifest for card metadata, project.ini for version and conformance.ini for emulator behavior. Keep the generated id stable. Copy local.ini.example to local.ini for private paths. Never commit local settings, binaries, firmware or keys. Everything in out/ can be rebuilt.
