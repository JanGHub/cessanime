# CessAnime

A modern desktop window for [ani-cli](https://github.com/pystardust/ani-cli): browse trending anime with posters,
open a show's page, pick an episode, play it in mpv, and let it remember what you watched and where you stopped.

## Install it (Windows 10/11, 64 bit)

Download **[CessAnime-Setup.exe](https://github.com/JanGHub/cessanime/releases/latest/download/CessAnime-Setup.exe)** and run it.
Everything it needs is inside. If Windows says "Windows protected your PC", click "More info", then "Run anyway": the program is not signed.

Or paste this into **PowerShell** (a normal window, not "as administrator"), it does the same:

```powershell
irm https://raw.githubusercontent.com/JanGHub/cessanime/main/install.ps1 | iex
```

When there is a newer version, an **Update** button appears at the top right: click it and the app replaces itself and restarts.

## Use it

- Type a title and press Enter. Results are sorted by popularity.
- The start page has tabs: **Trending now**, **For you**, **Top rated** (of all time), **Most popular** and **Airing now**.
  The button on the right limits each of them to one genre.
- Click a poster to open its page: a synopsis, watched progress, and every episode listed top to bottom.
  Click an episode to play it. **SUB / DUB** next to Play switches between Japanese and English audio. On DUB, episodes without an
  English dub are greyed out.
- The **Continue watching** card in the top bar lists every show you have started, the latest first. The **✕** under a poster takes
  a show off that list; your watched episodes are kept, and starting an episode puts it back. An episode counts as watched
  when you close the player past 80%. The next time you open a show, Play already points at the one to watch next.
- Long shows are split into blocks of 100 episodes, with buttons above the list.
- **Fast start:** the app looks up the stream before you press Play: for the episode Play points at, the one under the mouse,
  and the next one while you watch.
- **Bookmarks:** press the star next to Play to save a show; the **Bookmarks** button in the top bar lists them. Bookmarked posters carry a gold star.
- **For you** suggests shows, based on what you watched and liked, and says why. Press 👍 or 👎
  on a show's page or under a suggestion; likes count most, and shows similar to ones you dislike move down. A second click takes it back.
- **Download** saves the episode Play points at, in the chosen language, to `Downloads\CessAnime`; the show's page tells how far it is. Right-click any episode in the list to download that one.
- Click the logo to get back to the start page.

Your history, bookmarks and likes are stored in `%LOCALAPPDATA%\CessAnime` (`ani_gui_history.json`, `ani_gui_bookmarks.json`, `ani_gui_ratings.json`).
Covers and the last trending list are cached in its `cache` folder, so the app opens fast after the first start.

## Notes

- The streams come from the third-party site ani-cli uses. Check what is legal where you live. If that site is down, nothing plays.
- Not every episode has an English dub (a few have only the dub); the app then says so. Now and then the site labels one wrongly.
- For an airing show, the list corrects itself to the episodes that are really out a few seconds after you open the page.
- Only one window runs at a time: starting the app again brings the open one to the front.
- To remove it: Windows settings, Apps, CessAnime, Uninstall. Your history stays in `%LOCALAPPDATA%\CessAnime`, delete that folder to remove it too.
  If you had the old version: `scoop uninstall ani-cli mpv fzf yt-dlp ffmpeg` removes the tools it needed.

## Publish a new version

1. `pip install pillow pyinstaller`, then `python packaging/build.py 1.0.2` (a new number every time). This makes `build/CessAnime-Setup.exe`.
2. Commit and push.
3. `gh release create v1.0.2 build/CessAnime-Setup.exe build/version.txt`. From now on the Update button offers it to everyone.
