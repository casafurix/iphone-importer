# iPhone Importer

A small Windows app that copies photos and videos from a USB-connected iPhone by date range, then sorts them. It only copies: nothing on the phone is moved, changed or deleted.

## Use

1. Connect the iPhone, unlock it and tap **Trust**.
2. Choose the dates (India time) and a destination folder. Use a new folder for each trip or phone.
3. Check the preview, then copy. If it is interrupted, run it again and it carries on where it stopped.

Camera shots go in the main folder. Files without camera data (such as WhatsApp videos), screenshots and anything taken outside the dates go in subfolders.

## Build and install

Needs Windows 11, Python 3.12 and PowerShell 7. The finished app needs only PowerShell 7.

```powershell
.\build.ps1      # makes dist\iPhone Importer.exe
.\install.ps1    # installs it for the current user, with a Start menu shortcut
```

## Develop

- `python -m unittest discover -s tests` runs the tests with a fake phone.
- `.buildenv\Scripts\python.exe desktop.py --demo` opens the app with a fake phone (run `build.ps1` once first).
- [DESIGN.md](DESIGN.md) describes how the parts fit together and what was learned from a real iPhone.

Tested with an iPhone 17 only. `tool/` contains [ExifTool](https://exiftool.org) by Phil Harvey, under its own licence.
