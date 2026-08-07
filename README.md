# Vocabot — desk companion vocabulary tutor

Vocabot is a small desk robot that teaches you a new advanced word, listens
to you use it in a sentence, and gives you feedback — out loud and on its
own screen. It's built from three physical parts, and this repo is
organized to match them.

## The three physical parts

| Part | Role | Where it lives in this repo |
|---|---|---|
| 🧠 **Raspberry Pi 4** | The brain. Listens via microphone, figures out what you said, decides if you used the word correctly, and speaks the reply. | [`robot-brain/`](robot-brain) |
| 🖥️ **ESP32 touchscreen ("CYD")** | The face. Shows the clock, the word, the example sentence, and the speaker button. Talks to the brain over Wi-Fi (no wired connection). | [`display-firmware/`](display-firmware) |
| 📷 **XIAO ESP32S3 camera** | The eye. Currently unplugged / not in use — the wiring and firmware are kept here so it can be reconnected later. | [`camera-firmware/`](camera-firmware) |

Everything else supports those three:

| Folder | What's in it |
|---|---|
| [`setup-and-operations/`](setup-and-operations) | Scripts that install things on the Pi, start the robot, and keep its Wi-Fi connection alive if it drops. |
| [`docs-and-reference/`](docs-and-reference) | Wiring diagram, the project presentation, and background research papers. |

## How the parts talk to each other

The Pi and the touchscreen are **not wired together** — they're two
separate computers that talk over Wi-Fi. The Pi runs a small web server;
the touchscreen asks it "what should I show right now?" a few times a
second, and tells it "the user just tapped the screen" or "here's what the
user said" when relevant. See [`docs-and-reference/WIRING.md`](docs-and-reference/WIRING.md)
for the full diagram, including which wires connect to the Pi directly
(microphone, speaker, servo motor).

## A note on "where the code lives" vs. "what the robot actually runs"

The Raspberry Pi runs a single, flat folder of Python files (no
subfolders) — that's just how its deployment works. The `robot-brain/`
folder here groups those same files together for readability; copying a
file from `robot-brain/` onto the Pi still means copying it straight into
the Pi's home folder, not recreating this folder structure on the device
itself.

## Word bank

The list of words Vocabot teaches is hand-curated (not auto-generated from
a dictionary) so that every word, its two synonyms, and its example
sentence are genuinely accurate and appropriately difficult. See
[`robot-brain/curate_word_bank.py`](robot-brain/curate_word_bank.py) — running
it regenerates `robot-brain/word_bank.json`.
