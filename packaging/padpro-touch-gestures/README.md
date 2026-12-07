# Pad Pro touchscreen gesture fix

The optional user-local `padpro-touch-gestures` daemon calls KWin's
`Show Desktop` action directly on downward top-edge swipes. KWin's
`TouchEdges` and keyboard shortcut settings do not control this daemon.

Apply the patch on a tablet with the existing helper, as the Plasma user.

```sh
patch --dry-run -d "$HOME" -p1 < 0001-disable-top-edge-peek.patch
patch -b -d "$HOME" -p1 < 0001-disable-top-edge-peek.patch
systemctl --user restart padpro-touch-gestures.service
```

The change removes the top-edge gesture and preserves the other gestures.
