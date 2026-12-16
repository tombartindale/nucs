# Teleprompter knob pad

A three-button, one-knob USB macro pad (USB ID `1189:8890`, CH57x chip) set up to drive the
teleprompter. It is programmed with [ch57x-keyboard-tool](https://github.com/kriomant/ch57x-keyboard-tool)
(the release has a universal macOS build). The mapping is stored on the pad, so this is done once.

| Control        | Sends | Teleprompter                                   |
|----------------|-------|------------------------------------------------|
| Button 1       | F16   | voice follow on/off                            |
| Button 2       | F17   | play/pause                                     |
| Button 3       | F18   | back a bit: glides up about three lines        |
| Knob right     | F20   | faster                                         |
| Knob left      | F19   | slower; past 0 the script runs backwards       |
| Knob press     | F21   | nothing (the click is loud on a recording)     |

The prompter maps these in `PAD` in `ui/app/src/pages/PrompterPage.vue`.

## Programming the pad

Plug the pad in with its USB cable, then:

```sh
ch57x-keyboard-tool validate < prompter-pad.yaml && ch57x-keyboard-tool upload < prompter-pad.yaml
```

Unplug it and plug it back in so it picks up the new mapping.

## Checking what it sends

Open `pad-monitor.html` in a browser, click once, and use only the pad. It lists every key and
wheel event the browser receives and what the teleprompter does with it.

## Notes

- The knob ignored the plain `rows: 1, columns: 3, knobs: 1` layout and kept its factory
  ↑/↓. `prompter-pad.yaml` writes the knob keys to the slots right after the buttons and to the
  spare knob slots as well, which is what took.
- F16–F21 do nothing in most apps, but terminals turn them into escape codes, which zsh can
  partly match to a history key. If the knob scrolls shell history, run `cat -v`, turn the knob,
  and bind the sequences it prints to a no-op in `~/.zshrc`. Karabiner-Elements can instead drop
  the pad's keys in every app but the browser.
