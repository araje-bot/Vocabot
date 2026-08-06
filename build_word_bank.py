#!/usr/bin/env python3
"""
Builds word_bank.json from real open sources instead of hand-typed guesses:

  - Headwords: Academic Word List (AWL) Sublist 1, Coxhead (1998) -- the
    standard reference list for professional/academic vocabulary, which is
    exactly what the PRD's word bank is meant to contain.
  - Definitions, part of speech, synonyms, example sentences: NLTK WordNet
    (offline lexical database).
  - Difficulty: wordfreq's Zipf frequency score, computed locally -- rarer
    word => higher difficulty, instead of an arbitrary hand-set number.

NOTE ON RUNNING THIS: NLTK's import-time security check (CWE-427 mitigation,
see nltk/inisec.py) blocks importing its `regex` dependency from certain
working directories. Run this script from a neutral directory, e.g.:
    cd /tmp && python3 "/path/to/build_word_bank.py"
The script uses an absolute output path, so where you `cd` from doesn't
affect where word_bank.json ends up.
"""

import json
from pathlib import Path

from nltk.corpus import wordnet as wn
from wordfreq import zipf_frequency

OUTPUT_PATH = Path("/Users/araje/Desktop/Claude/Humanoid Applications/word_bank.json")

WN_POS = {"n": wn.NOUN, "v": wn.VERB, "a": wn.ADJ, "r": wn.ADV}
POS_LABEL = {"n": "noun", "v": "verb", "a": "adjective", "r": "adverb"}

# AWL Sublist 1 headwords (Coxhead, 1998), with a target part of speech for
# each -- most AWL words can be multiple parts of speech; this picks the
# sense that's most useful to teach for professional/academic writing.
WORDS = [
    ("analyze", "v"), ("approach", "n"), ("area", "n"), ("assess", "v"),
    ("assume", "v"), ("authority", "n"), ("available", "a"), ("benefit", "n"),
    ("concept", "n"), ("consist", "v"), ("context", "n"), ("contract", "n"),
    ("create", "v"), ("define", "v"), ("derive", "v"), ("distribute", "v"),
    ("economy", "n"), ("environment", "n"), ("establish", "v"), ("estimate", "v"),
    ("evident", "a"), ("export", "v"), ("factor", "n"), ("finance", "n"),
    ("formula", "n"), ("function", "n"), ("identify", "v"), ("income", "n"),
    ("indicate", "v"), ("individual", "n"), ("interpret", "v"), ("involve", "v"),
    ("issue", "n"), ("labor", "n"), ("legal", "a"), ("major", "a"),
    ("method", "n"), ("occur", "v"), ("period", "n"), ("policy", "n"),
    ("principle", "n"), ("proceed", "v"), ("process", "n"), ("require", "v"),
    ("research", "n"), ("respond", "v"), ("role", "n"), ("section", "n"),
    ("sector", "n"), ("significant", "a"), ("similar", "a"), ("source", "n"),
    ("specific", "a"), ("structure", "n"), ("theory", "n"), ("vary", "v"),
]


def best_synset(word, pos):
    synsets = wn.synsets(word, pos=WN_POS[pos])
    if not synsets:
        return None
    # Prefer a synset that actually has an example sentence.
    with_example = [s for s in synsets if s.examples()]
    return (with_example or synsets)[0]


def build_entry(word, pos, idx):
    syn = best_synset(word, pos)
    if syn is None:
        return None

    definition = syn.definition()
    # WordNet examples belong to the synset, not the specific lemma -- so an
    # example can legitimately demonstrate a *different* word from the same
    # synset (e.g. "create"'s example might say "make"). Only use one that
    # actually contains our target word; otherwise fall back to a template.
    on_word_examples = [e for e in syn.examples() if word.lower() in e.lower()]
    if on_word_examples:
        raw = on_word_examples[0]
        example_sentence = raw[0].upper() + raw[1:]
    else:
        example_sentence = (
            f"The team needs to {word} this before moving forward."
            if pos == "v" else f"That is a clear example of {word}."
        )
    if not example_sentence.endswith("."):
        example_sentence += "."

    replaces = sorted({
        lemma.name().replace("_", " ")
        for lemma in syn.lemmas()
        if lemma.name().lower() != word.lower() and "_" not in lemma.name()
    })[:3]
    if not replaces:
        replaces = [word]   # fallback so the field is never empty

    zipf = zipf_frequency(word, "en")
    difficulty = 1 if zipf >= 4.3 else 2   # rarer (lower Zipf) = harder

    return {
        "id": f"v-{idx:04d}",
        "word": word,
        "part_of_speech": POS_LABEL[pos],
        "definition": definition,
        "example_sentence": example_sentence,
        "replaces": replaces,
        "category": "academic",
        "difficulty": difficulty,
        "zipf_frequency": round(zipf, 2),   # kept for transparency/debugging
    }


def main():
    entries = []
    skipped = []
    for i, (word, pos) in enumerate(WORDS, start=1):
        entry = build_entry(word, pos, i)
        if entry:
            entries.append(entry)
        else:
            skipped.append(word)

    OUTPUT_PATH.write_text(json.dumps(entries, indent=2))
    print(f"Wrote {len(entries)} words to {OUTPUT_PATH}")
    if skipped:
        print(f"Skipped (no WordNet synset found for the target POS): {skipped}")


if __name__ == "__main__":
    main()
