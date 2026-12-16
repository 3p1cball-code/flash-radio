# Flash Radio for Monocell

The client uses [Monocell](https://github.com/3p1cball-code/monocell)'s own audio player, window manager, menus and spectrum analyser. It needs FFmpeg and a working Monocell audio sink. No browser, GPU or AI service is needed on the listening machine.

1. Copy `flashradio.py` into `monocell/apps/` in your Monocell installation.
2. If the launcher is not already present, add this entry to `REGISTRY` in `monocell/app.py`, next to Music:

   ```python
   ('flashradio', 'flashradio', 'Flash Radio', ')))', 'Live radio', 'Media'),
   ```
3. Before launching Monocell, set `FLASH_RADIO_URL=http://radio-host:6868` in its environment (use the actual server address; the bundled client defaults to localhost). Save open documents, restart Monocell and choose **Media → Flash Radio**.

| Key | Action |
|---|---|
| Space, + / - | Local playback and volume |
| L | Local interface language (English / German) |
| M, G | Model or genre menu; `>>` opens the next page |
| Left / right | Previous / next genre |
| Up / down | Variation in steps of five; click or drag for finer control |
| V, B, D, P | Vocals, tempo, duration and prompt |
| Enter | Apply pending settings to the shared station |
| N | Skip for all listeners if another track is ready |

Closing the window disconnects this listener. The station can continue playing for others.
