from normalizer import _split_inline_options

tests = {
    "STANDARD": "Stem 1) A 2) B 3) C 4) D",
    "FUSED": "Stem 1) 10 kW 2) 15 kW 3) 20 kW4) 25 kW",
    "MATH": r"Stem $$A \quad 2) B \quad 3) C \quad 4) D$$",
}

for name, source in tests.items():
    stem, options = _split_inline_options(source)
    print(f"\n{name}: {len(options)} options")
    for index, option in enumerate(options, 1):
        print(f"  {index}. {option}")