# eShelf

Give an old Kindle or tablet a second life as a picture frame for your books. Each screen draws the cover of a book from
your [Audiobookshelf](https://www.audiobookshelf.org) library, slowly, then moves on to another one.

![Four of the drawing styles, part way through](docs/styles.png)

- Use as many screens as you like. No two show the same book at the same time.
- Each screen has its own name, libraries, timing, drawing speed and style, set from a control page.
- In color on color tablets, or in black and white like e-ink if you prefer.
- Seven styles: one unbroken line, a pencil sketch, dots, closing in from the top and bottom, tiles, a spiral, or just
  the picture. Or let it pick a different one for each book.

## What you need

- An Audiobookshelf server with some books in it.
- Something that is always on to run the eShelf server, such as a NAS or a Raspberry Pi.
- Old screens:

| Screen | How it joins | Tested on |
|---|---|---|
| Tablet, phone or computer | Open a web page | A phone and a current desktop browser |
| Android 4.4 or newer | Install the app, or open the web page | Pixel 9 Pro XL (Android 17) |
| Jailbroken Kindle with a touch screen | Install the app | Paperwhite 5 (11th generation) |
| Kindle, Kobo, PocketBook, reMarkable or anything else with KOReader | Add the KOReader plugin | Paperwhite 5 (11th generation), with KOReader 2026.07.1 |

Other Kindles should work if [KOReader](https://koreader.rocks) runs on them, but nobody has tried yet. Kindles from
before 2012 and color Kindles won't. If you try one, please say how it went.

## 1. Start the server

Copy `settings.example.ini` to `settings.ini` and fill in the address and API key of your Audiobookshelf. Then, with Docker:

```
docker compose up -d
```

Or with Python 3.10 or newer:

```
pip install -r requirements.txt
python server.py
```

On Linux, `eshelf.service` keeps it running without Docker.

Open `http://your-server:8400`. That's the control page.

> **Keep it on your home network.** There is no login: anyone who can open the control page can see your covers and change
> the screens. Don't open port 8400 to the internet.

## 2. Add screens

### Any tablet, phone or computer

Open `http://your-server:8400/screen` in its browser and tap the page once to fill the screen. In the tablet's settings,
turn off the automatic screen lock and keep it plugged in.

### An Android device, with the app

The app shows the same page, but fills the screen by itself, keeps it on while it's open, and picks up again when the
server comes back.

Download `eShelf.apk` from the [latest release](../../releases/latest) on the device and open it. Android will ask you to
allow installing it. Then open **eShelf** and type your server's address. Go back to change the address or close the app.

To build it yourself, open the `android` folder in Android Studio, or run `gradle assembleDebug` in it with JDK 17,
Gradle 8.9 and the Android SDK.

### A Kindle, with its own app

This opens straight from the Kindle's library instead of from KOReader. You need a
[jailbroken](https://kindlemodding.org) Kindle with KOReader installed, because the app borrows KOReader's screen code.
Jailbreaking is at your own risk, and a Kindle software update can undo it.

1. Put your server's address in `kindle/eshelf/server.txt`.
2. Connect the Kindle to your computer. Copy the `kindle/eshelf` folder to the top level of the Kindle, and
   `kindle/documents/eShelf.sh` into its `documents` folder.
3. Eject it, connect it to Wi-Fi, and open **eShelf** from your library.

Tap anywhere, or press the power button, to close it. If it ever gets stuck, hold the power button for 40 seconds.

The Kindle stays awake while the app is open, so keep it plugged in. The first time it runs, it makes `id.txt` in the
`eshelf` folder. Don't copy that file to another Kindle, or the server will mistake one for the other.

If something goes wrong, look in `log.txt` and `errors.txt` in that same folder.

### A Kindle, Kobo, PocketBook or other e-reader, with KOReader

1. Install [KOReader](https://koreader.rocks) on it. A Kindle has to be [jailbroken](https://kindlemodding.org) first.
2. Download `eshelf.koplugin.zip` from the [latest release](../../releases/latest) and unzip it. Copy the `eshelf.koplugin`
   folder into the `plugins` folder inside KOReader's own folder, then restart KOReader. On a Kindle connected to your
   computer, that's `koreader/plugins`.
3. In KOReader's menu, open **Tools**, **More tools**, **eShelf**, then **Show book covers**. The first time, it asks for
   your server's address.

Tap anywhere, or press the power button, to go back to KOReader. The e-reader stays awake while the covers are showing, so
keep it plugged in. Covers are in gray, even on a color screen.

## 3. Set them up

Each screen shows up on the control page within a few seconds. Click its name to rename it, and pick its libraries,
drawing style and timing: how long each book stays, and how long the drawing takes. **Next book** changes the cover right away.
If a screen stops answering, **Remove** takes it off the page and frees its book. It can join again at any time.

- A new screen shows plain pictures until its first drawings are ready, about 10 seconds a book.
- Libraries need more books than there are screens showing them. If they run out, a screen keeps the book it has.
- Books without a cover are skipped.
- Drawings are made a few books ahead, so big libraries are fine. It keeps the latest 500, about 90 MB.

## Making it your own

`etch.py` holds the drawing styles. To add one, return the points in the order they should appear, and give it a name in
`STYLES`. It then shows up on the control page, and works on every screen without changing them.

Run all the tests before you send in a change. The Kindle app is tested on a pretend screen, so you don't need a Kindle:

```
pip install -r requirements.txt lupa
python test_all.py
```

The KOReader plugin has its own test, on Linux. It uses the plugin inside a real KOReader, on a pretend screen. Unpack
KOReader's Linux version (`koreader-linux-x86_64`) somewhere, then:

```
koreader/test_plugin.sh path/to/koreader
```

## Roadmap

Next up:

- Try it on an old Linux tablet: a 2013 Nexus 7 running Ubuntu Touch.

Ideas, not promises. If you have one of these devices, help is very welcome:

- Trying the KOReader plugin on a Kobo, PocketBook or reMarkable.
- Color Kindles.
- Showing your own photos as well as book covers.

## License

Copyright (C) 2026 the eShelf contributors. Free to use, change and share under the
[GNU AGPL, version 3](LICENSE). If you share a changed version, or let other people use one over a network, you have to
share its source code too.
