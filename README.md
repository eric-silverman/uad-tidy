# uad-tidy

Moves the UAD-2 plugins you don't use out of your plugin folders on a Mac, and back.
UAD Software installs every plugin, including the ones you don't own. This keeps your plugin lists short.

## Install

    git clone https://github.com/eric-silverman/uad-tidy.git

Or use **Code > Download ZIP** on GitHub and unzip it.

Needs macOS and Python 3.9+, nothing else. If `python3` is missing, run `xcode-select --install`.

## Before you start

- Quit your DAW first, and let it rescan plugins afterwards.
- Sessions that use a moved plugin won't find it until you restore it.
- You may be asked for your Mac password: some plugin folders need admin rights to change.
- Nothing is deleted. Plugins move to `~/UAD_Backup`, so they still take up disk space.

## Use

**Guided menus:** double-click `UAD Tidy.command`, or run `./uad.py`.

If macOS blocks the downloaded file, allow it in System Settings > Privacy & Security, or run `./uad.py` in Terminal.

Or use commands:

    ./uad.py scan                 # what's installed
    ./uad.py choose               # full-screen checklist: keep or move
    ./uad.py move '*ampeg*'       # or mark from the command line (also: keep)
    ./uad.py list                 # your choices
    ./uad.py plan                 # preview
    ./uad.py apply                # move to ~/UAD_Backup/<date>
    ./uad.py restore              # undo the last move
    ./uad.py restore cambridge    # bring back one plugin
    ./uad.py restore --from PATH  # copy plugins from any folder or drive
    ./uad.py duplicates           # find extra copies and move them
    ./uad.py permissions          # show; own / share / unshare to change
    ./uad.py links                # UAD downloads, release notes, uninstaller
    ./uad.py import OLD.command   # choices from UAD Plugins Tool

After a UAD update, preview and run the cleanup again. Plugins you haven't decided on are never moved.
Choices are in `~/.config/uad-tidy/plugins.txt`. UADx native plugins are never touched.

Tests: `python3 test_uad.py`

## Credits and license

Inspired by [UAD Plugins Tool](https://shop.ryansummer.com/p/uad-plugins-tool/) by Ryan Summer.

Not affiliated with or endorsed by Universal Audio. UAD is their trademark. Use at your own risk.

[MIT](LICENSE)
