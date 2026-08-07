#!/usr/bin/env python3
"""Builds word_bank.json from a hand-curated advanced-vocabulary table.

Supersedes build_word_bank.py (which pulled Academic Word List sublist 1
plus WordNet definitions). That approach produced two problems this one
fixes:

  * The AWL sublist-1 words weren't difficult. Measured on the generated
    bank: zipf frequency 3.5-5.5, i.e. words like "area", "research" and
    "process" -- useful academic vocabulary, but nothing a learner asking
    for hard words would find challenging.
  * WordNet definitions ran long and clause-heavy, and WordNet synonyms
    were unreliable for teaching: it offered "analyse" as a synonym for
    "analyze" (a spelling variant, not a synonym) and "canvas"/"canvass"
    for the same entry.

So definitions, synonyms and examples here are all written by hand:
  * definition -- one short clause, readable on a 320x240 screen
  * synonyms   -- two genuinely distinct words (never spelling variants,
                  never each other's duplicates)
  * example    -- one natural sentence, kept under ~95 chars so it fits
                  the display's non-scrolling area without truncation

Run:  python3 curate_word_bank.py
"""

from __future__ import annotations

import json
from pathlib import Path

# (word, part_of_speech, definition, [syn1, syn2], example)
WORDS: list[tuple[str, str, str, list[str], str]] = [
    ("ubiquitous", "adjective", "present or found everywhere",
     ["omnipresent", "pervasive"],
     "Smartphones have become ubiquitous in everyday life."),
    ("meticulous", "adjective", "showing great attention to detail",
     ["thorough", "painstaking"],
     "She kept meticulous records of every transaction."),
    ("ephemeral", "adjective", "lasting for a very short time",
     ["fleeting", "transient"],
     "Fame can be ephemeral, fading within a single season."),
    ("pragmatic", "adjective", "dealing with things in a sensible, realistic way",
     ["practical", "realistic"],
     "We need a pragmatic solution, not a perfect one."),
    ("ambiguous", "adjective", "open to more than one interpretation",
     ["unclear", "vague"],
     "His answer was ambiguous and left everyone uncertain."),
    ("candid", "adjective", "truthful and straightforward",
     ["frank", "honest"],
     "She gave a candid account of her own mistakes."),
    ("coherent", "adjective", "logical and consistent",
     ["logical", "consistent"],
     "He presented a coherent argument for the change."),
    ("diligent", "adjective", "showing careful and persistent effort",
     ["hardworking", "industrious"],
     "Her diligent preparation paid off in the final exam."),
    ("eloquent", "adjective", "fluent and persuasive in speech or writing",
     ["articulate", "expressive"],
     "The speaker was eloquent and held everyone's attention."),
    ("feasible", "adjective", "possible to do easily or conveniently",
     ["achievable", "workable"],
     "The plan is feasible within our current budget."),
    ("impeccable", "adjective", "without any flaws",
     ["flawless", "faultless"],
     "His manners were impeccable throughout the dinner."),
    ("inevitable", "adjective", "certain to happen and impossible to avoid",
     ["unavoidable", "certain"],
     "Change was inevitable once the new law passed."),
    ("lucid", "adjective", "clear and easy to understand",
     ["clear", "intelligible"],
     "She gave a lucid explanation of a difficult theory."),
    ("obsolete", "adjective", "no longer used or useful",
     ["outdated", "antiquated"],
     "That software became obsolete within two years."),
    ("plausible", "adjective", "seeming reasonable or probable",
     ["believable", "credible"],
     "He offered a plausible reason for arriving late."),
    ("resilient", "adjective", "able to recover quickly from difficulties",
     ["tough", "adaptable"],
     "Children are remarkably resilient after setbacks."),
    ("scrutinize", "verb", "examine something closely and critically",
     ["inspect", "examine"],
     "Auditors will scrutinize every expense report."),
    ("tenacious", "adjective", "holding firmly to a purpose; persistent",
     ["persistent", "determined"],
     "She was tenacious in her search for the truth."),
    ("versatile", "adjective", "able to adapt to many different functions",
     ["adaptable", "flexible"],
     "It is a versatile tool that handles many jobs."),
    ("arbitrary", "adjective", "based on random choice rather than reason",
     ["random", "unjustified"],
     "The deadline felt arbitrary and rather unfair."),
    ("benevolent", "adjective", "well meaning and kindly",
     ["kind", "charitable"],
     "A benevolent donor funded the entire library."),
    ("concise", "adjective", "giving information clearly in few words",
     ["brief", "succinct"],
     "Keep your summary concise and easy to scan."),
    ("deter", "verb", "discourage someone from doing something",
     ["discourage", "dissuade"],
     "Higher fines may deter reckless driving."),
    ("formidable", "adjective", "inspiring respect or fear through size or skill",
     ["daunting", "intimidating"],
     "They faced a formidable opponent in the final."),
    ("gregarious", "adjective", "fond of company; sociable",
     ["sociable", "outgoing"],
     "He is gregarious and makes friends very easily."),
    ("hinder", "verb", "create difficulties that delay something",
     ["impede", "obstruct"],
     "Heavy rain could hinder the rescue effort."),
    ("inherent", "adjective", "existing as a natural, inseparable part",
     ["intrinsic", "innate"],
     "There are inherent risks in any investment."),
    ("mitigate", "verb", "make something less severe or harmful",
     ["alleviate", "lessen"],
     "Planting trees can mitigate the summer heat."),
    ("novice", "noun", "a person new to an activity; a beginner",
     ["beginner", "newcomer"],
     "As a novice, he asked a great many questions."),
    ("obscure", "adjective", "not well known or hard to understand",
     ["unclear", "cryptic"],
     "The reference was obscure to most of the readers."),
    ("profound", "adjective", "very great, deep, or intense",
     ["deep", "intense"],
     "The book had a profound effect on her thinking."),
    ("reluctant", "adjective", "unwilling and hesitant",
     ["hesitant", "unwilling"],
     "He was reluctant to share the news with anyone."),
    ("substantiate", "verb", "support a claim with evidence",
     ["verify", "corroborate"],
     "You must substantiate that claim with real data."),
    ("trivial", "adjective", "of little value or importance",
     ["insignificant", "minor"],
     "Try not to waste time on trivial details."),
    ("viable", "adjective", "capable of working successfully",
     ["workable", "practicable"],
     "Is this a viable business model for next year?"),
    ("adept", "adjective", "very skilled at something",
     ["skilled", "proficient"],
     "She is adept at solving complex problems."),
    ("compelling", "adjective", "holding attention; convincing",
     ["persuasive", "gripping"],
     "He made a compelling case for reforming the rules."),
    ("discern", "verb", "perceive or recognize something",
     ["perceive", "distinguish"],
     "It was hard to discern his real motive."),
    ("exemplify", "verb", "be a typical example of something",
     ["illustrate", "typify"],
     "Her work exemplifies careful, patient research."),
    ("futile", "adjective", "producing no useful result",
     ["pointless", "fruitless"],
     "Further argument seemed futile at that stage."),
    ("innovative", "adjective", "introducing new methods or ideas",
     ["inventive", "original"],
     "They developed an innovative approach to recycling."),
    ("intricate", "adjective", "very complicated or detailed",
     ["complex", "elaborate"],
     "The watch has an intricate internal mechanism."),
    ("prudent", "adjective", "acting with care and thought for the future",
     ["sensible", "cautious"],
     "It is prudent to save money for emergencies."),
    ("redundant", "adjective", "not needed; more than is necessary",
     ["superfluous", "unnecessary"],
     "Please remove the redundant sentences from the draft."),
    ("skeptical", "adjective", "not easily convinced; having doubts",
     ["doubtful", "unconvinced"],
     "She remained skeptical of the company's promise."),
    ("articulate", "verb", "express an idea clearly in words",
     ["express", "convey"],
     "He could not articulate his concerns very clearly."),
    ("ascertain", "verb", "find something out for certain",
     ["determine", "establish"],
     "We must ascertain the exact cause of the failure."),
    ("conducive", "adjective", "making a particular outcome more likely",
     ["favourable", "helpful"],
     "A quiet room is conducive to focused study."),
    ("detrimental", "adjective", "tending to cause harm",
     ["harmful", "damaging"],
     "Constant stress is detrimental to your health."),
    ("empirical", "adjective", "based on observation rather than theory",
     ["observed", "factual"],
     "The claim still lacks solid empirical support."),
    ("exacerbate", "verb", "make a problem worse",
     ["worsen", "aggravate"],
     "Ignoring the leak will only exacerbate the damage."),
    ("indispensable", "adjective", "absolutely necessary",
     ["essential", "vital"],
     "Good sleep is indispensable for clear thinking."),
    ("nuance", "noun", "a very subtle difference in meaning or tone",
     ["subtlety", "distinction"],
     "He missed the nuance in her polite reply."),
    ("paramount", "adjective", "more important than anything else",
     ["supreme", "foremost"],
     "Safety is paramount on any construction site."),
    ("reconcile", "verb", "make two things consistent, or restore friendship",
     ["settle", "harmonize"],
     "They tried to reconcile the two conflicting reports."),
    ("subsequent", "adjective", "coming after something else in time",
     ["following", "later"],
     "Subsequent tests confirmed the original result."),
    ("candour", "noun", "the quality of being open and honest",
     ["frankness", "openness"],
     "Her candour during the review surprised everyone."),
    ("alleviate", "verb", "make suffering or a problem less severe",
     ["ease", "relieve"],
     "The medicine helped alleviate his back pain."),
    ("astute", "adjective", "having sharp judgement; shrewd",
     ["shrewd", "perceptive"],
     "She made an astute observation about the market."),
    ("cumbersome", "adjective", "large or complicated and hard to use",
     ["unwieldy", "burdensome"],
     "The old approval process was slow and cumbersome."),
]

MAX_EXAMPLE_CHARS = 95


def main() -> None:
    out = []
    seen: set[str] = set()
    for i, (word, pos, definition, syns, example) in enumerate(WORDS, start=1):
        assert word not in seen, f"duplicate word: {word}"
        seen.add(word)
        # Guard the invariants the display and teaching flow rely on.
        assert len(syns) == 2, f"{word}: need exactly 2 synonyms"
        assert syns[0].lower() != syns[1].lower(), f"{word}: synonyms are duplicates"
        for s in syns:
            assert s.lower() != word.lower(), f"{word}: synonym repeats the word"
            # Catches spelling variants like analyze/analyse, which WordNet
            # happily returned as "synonyms" and which teach nothing.
            assert not (
                len(s) == len(word) and sum(a != b for a, b in zip(s.lower(), word.lower())) <= 1
            ), f"{word}: '{s}' looks like a spelling variant, not a synonym"
        assert len(example) <= MAX_EXAMPLE_CHARS, (
            f"{word}: example is {len(example)} chars (max {MAX_EXAMPLE_CHARS})"
        )
        # Match on the stem, not the exact word: examples read better with
        # natural inflections ("exemplifies" for "exemplify"), and the point
        # of this check is to catch an example that doesn't demonstrate the
        # word at all, not to forbid conjugation.
        stem = word.lower()[: max(4, len(word) - 2)]
        assert stem in example.lower(), (
            f"{word}: example does not actually use the word (stem {stem!r})"
        )
        out.append({
            "id": f"v-{i:04d}",
            "word": word,
            "part_of_speech": pos,
            "definition": definition,
            "example_sentence": example,
            "synonyms": syns,
            "category": "advanced",
            "difficulty": 3,
        })

    path = Path(__file__).parent / "word_bank.json"
    path.write_text(json.dumps(out, indent=2) + "\n")
    print(f"wrote {len(out)} words to {path}")


if __name__ == "__main__":
    main()
