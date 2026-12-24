import base64
import io
import json
import shutil
import subprocess
import os
import sys
import time
from pathlib import Path

import pytest
from PIL import Image, ImageOps
from fastapi.testclient import TestClient

SERVICE_DIR = Path(__file__).resolve().parent
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

import app as mineru_app  # noqa: E402
import geometry_parser as gp  # noqa: E402


def _geometry_chars(text, gaps, *, size=10.0, char_width=5.0, tops=None, sizes=None):
    """Build one-line character boxes with explicit inter-character gaps."""
    chars = []
    x = 0.0
    tops = tops or [0.0] * len(text)
    sizes = sizes or [size] * len(text)
    for i, char in enumerate(text):
        width = char_width * sizes[i] / size
        chars.append({"text": char, "x0": x, "x1": x + width,
                      "top": tops[i], "bottom": tops[i] + sizes[i], "size": sizes[i]})
        x += width
        if i < len(text) - 1:
            x += gaps[i]
    return chars


def test_reconstruct_linear_text_uses_measured_font_relative_gaps():
    # Tiny PDF kerning gaps inside words must not become spaces; a real word
    # gap should remain, including for compact letter/digit combinations.
    chars = _geometry_chars("metalmV", [0.2, 0.1, 0.2, 0.1, 0.2, 0.2])
    assert gp.reconstruct_linear_text(chars) == "metalmV"

    chars = _geometry_chars("wordgap", [0.2, 0.1, 0.2, 4.0, 0.2, 0.2])
    assert gp.reconstruct_linear_text(chars) == "word gap"

    chars = _geometry_chars("818", [0.1, 0.1])
    assert gp.reconstruct_linear_text(chars) == "818"

    # Source crop boxes show roughly 2 pt between words at 12 pt font size,
    # while adjacent glyphs inside the printed tokens have gaps <= 0 pt.
    chars = _geometry_chars("100km", [0.0, 0.0, 2.04, 0.0], size=12.0, char_width=5.0)
    assert gp.reconstruct_linear_text(chars) == "100 km"


@pytest.mark.parametrize(
    "text, expected",
    [
        ("ms", "ms"),
        ("10", "10"),
        ("818", "818"),
    ],
)
def test_reconstruct_linear_text_keeps_tight_math_and_word_glyphs(text, expected):
    assert gp.reconstruct_linear_text(_geometry_chars(text, [0.2] * (len(text) - 1))) == expected


def test_reconstruct_linear_text_keeps_superscripts_and_math_spacing():
    # Base and superscript are close enough to attach; a following word gap
    # remains intact. The parser must not split the exponent or unit.
    text = "ms2"
    chars = _geometry_chars(text, [0.2, 0.2], tops=[0.0, 0.0, -2.0], sizes=[10.0, 10.0, 6.0])
    assert gp.reconstruct_linear_text(chars) == "$ms^{2}$"


@pytest.mark.parametrize("text,gap,expected", [
    ("is3", 1.445, "is 3"),         # Q27, bold prose to equation
    ("0.02\uf06dF", 1.154, "0.02 μF"),  # Q36, Symbol font
    ("cosec", 1.386, "cosec"),     # Q22, roman to italic
])
def test_sample_font_switch_gaps(text, gap, expected):
    boundary = {"is3": 2, "0.02\uf06dF": 4, "cosec": 3}[text]
    gaps = [0.0] * (len(text) - 1)
    gaps[boundary - 1] = gap
    chars = _geometry_chars(text, gaps, size=12)
    for i, char in enumerate(chars):
        char["fontname"] = "first" if i < boundary else "second"
    assert gp.reconstruct_linear_text(chars) == expected


def test_no_stem_crop_keeps_source_and_critical_signal(tmp_path):
    raw = "9 \uf024i\uf02b\uf062"
    item = mineru_app._geometry_question_to_serverworld(
        {"number": 1, "stem_text": raw, "stem_image": "missing.png"}, tmp_path)
    assert item["q"] == raw and not item["stem_image"]
    assert item["uncertainty"]["level"] == "CRITICAL"
    assert item["content_blocks"] == [{"type": "TEXT", "value": raw}]


def _ink(image):
    gray = image.convert("L")
    return gray.crop(ImageOps.invert(gray).getbbox())


def _rgb_ink(image):
    bounds = ImageOps.invert(image.convert("L")).getbbox()
    assert bounds, "blank formula"
    return image.convert("RGB").crop(bounds)


def _decode_png(uri):
    return Image.open(io.BytesIO(base64.b64decode(uri.split(",", 1)[1])))


def _assert_boundary_pixels(pdf_path, by_num):
    # Independent whitespace boundaries in full-page PDF points, excluding labels.
    # Inspect both neighbors, including the +C touching Q24's second marker.
    rows = [
        (1, 7, 766, 789, [(98, 145), (205, 235), (314, 360), (457, 510)]),
        (3, 20, 490, 530, [(100, 193), (244, 325), (359, 425), (460, 535)]),
        (3, 21, 579, 626, [(100, 220), (244, 340), (352, 444), (460, 535)]),
        (4, 23, 55, 98, [(102, 193), (212, 302), (317, 409), (426, 532)]),
        (4, 24, 181, 214, [(102, 310.8), (324, 535)]),
        (4, 24, 219, 252, [(102, 304), (319, 535)]),
        (5, 34, 264, 297, [(267, 370), (424, 522)]),
        (5, 34, 299, 330, [(280, 366), (424, 515)]),
        (5, 38, 613, 634, [(85, 168), (195.6, 285), (308, 400), (423, 510)]),
        (8, 71, 487, 526, [(87, 180), (206, 295), (317, 374), (388, 500)]),
    ]
    # Exclude the page frame, but include all remaining ink in the stem,
    # including any leaked numerators below the actual question.
    stems = {3: [(20, 435, 488), (23, 731, 786)], 4: [(24, 101, 180)], 8: [(71, 467, 487)]}
    with gp.pdfplumber.open(pdf_path) as pdf:
        counts = {}
        for pg in sorted({row[0] for row in rows}):
            source = pdf.pages[pg - 1].to_image(resolution=gp.RENDER_DPI)

            def reference(window):
                return _rgb_ink(source.original.crop(tuple(int(v * source.scale) for v in window)))

            for page, n, top, bottom, spans in rows:
                if pg != page:
                    continue
                for left, right in spans:
                    idx = counts.get(n, 0)
                    counts[n] = idx + 1
                    actual = _rgb_ink(_decode_png(by_num[n]["optionImages"][idx]))
                    assert actual == reference((left, top, right, bottom)), (n, idx + 1)
            for n, top, bottom in stems.get(pg, []):
                im = _decode_png(by_num[n]["stem_image"])
                im = im.crop((14, 0, im.width - 14, im.height))
                if n == 23:
                    # Continuation crosses two horizontal page frames. Only
                    # the frames may remain below the page-three stem.
                    for y in range(120, im.height):
                        strip = im.crop((0, y, im.width, y + 1)).convert("L")
                        assert strip.getextrema()[0] == strip.getextrema()[1], y
                    im = im.crop((0, 0, im.width, 120))
                assert _rgb_ink(im) == reference((50, top, 543, bottom)), n
        assert len(counts) == 8 and set(counts.values()) == {4}


def _assert_pua_review(by_num):
    expected_pua = {1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13, 15, 16, 17, 18, 19, 20,
                    21, 22, 23, 24, 25, 33, 34, 37, 38, 39, 40, 43, 46, 48, 71, 72, 73, 74}
    expected_fig_review = {28, 50}
    assert {n for n, q in by_num.items() if q.get("rawStemText")} == expected_pua | expected_fig_review
    for n in expected_pua:
        q = by_num[n]
        assert q["q"] == "" and gp.has_pua_or_replacement(q["rawStemText"]), n
        assert q["image"] == q["stem_image"] == q["visualFallbackStem"] and q["image"], n
        assert q["uncertainty"]["level"] == "CRITICAL", n
        assert any(s["code"] == "unmapped_pua_glyph" and s["severity"] == "CRITICAL"
                   for s in q["uncertainty"]["signals"]), n
    for n in expected_fig_review:
        q = by_num[n]
        assert q["q"] == "" and not gp.has_pua_or_replacement(q["rawStemText"]), n
        assert q["image"] == q["stem_image"] == q["visualFallbackStem"] and q["image"], n
        assert q["uncertainty"]["level"] == "CRITICAL", n
        assert "figure_boundary_review" in q["flags"]["review"], n
        assert any(s["code"] == "verify_figure" and s["severity"] == "CRITICAL"
                   for s in q["uncertainty"]["signals"]), n


@pytest.mark.skipif(not os.environ.get("GEOMETRY_TEST_PDF"), reason="Sample PDF not set")
def test_keep_marker_if_strip_would_discard_neighboring_formula():
    # Deliberately widen Q24 B into A's last term. A valid marker alone
    # cannot authorize erasing other ink in its strip.
    with gp.pdfplumber.open(os.environ["GEOMETRY_TEST_PDF"]) as pdf:
        page = pdf.pages[3]
        fused = next(w for w in page.extract_words() if w["text"].endswith("C2)") and 190 < w["top"] < 195)
        digit = next(c for c in page.chars if c["text"] == "2" and fused["x0"] < c["x0"] < fused["x1"]
                     and fused["top"] <= c["top"] < fused["bottom"])
        word = dict(fused, text="2)", x0=digit["x0"], top=digit["top"])
        marker = {"word": word, "label": "2", "x1": word["x1"]}
        unsafe = (291, 181, 535, 214)
        assert gp.render_option_image(page, unsafe, marker) == gp.render_cropped_image(page, unsafe)
        safe = (310.8, 181, 535, 214)
        assert gp.render_option_image(page, safe, marker).width < gp.render_cropped_image(page, safe).width


def _assert_option_pixels(pdf_path, by_num):
    # Independent windows on the original first page, excluding the markers.
    # Q2 extends past x=190 / 412 pt to include the final k-hat and parenthesis.
    with gp.pdfplumber.open(pdf_path) as pdf:
        page = pdf.pages[0]
        source = page.to_image(resolution=gp.RENDER_DPI)
        for n, ys in [(2, [320, 320, 360, 360]), (4, [494]*4), (5, [630]*4)]:
            for idx, y in enumerate(ys):
                x = 97 + (216 * (idx % 2) if n == 2 else 108 * idx)
                window = (x, y - 13, x + (125 if n == 2 else 70), y + 24)
                expected = _ink(source.original.crop(tuple(int(v * source.scale) for v in window)))
                data = by_num[n]["optionImages"][idx].split(",", 1)[1]
                actual = _ink(Image.open(io.BytesIO(base64.b64decode(data))))
                assert actual.size == expected.size, (n, idx + 1, actual.size, expected.size)
                assert actual.tobytes() == expected.tobytes(), (n, idx + 1)


@pytest.mark.skipif(not os.environ.get("GEOMETRY_TEST_PDF"), reason="Sample PDF not set")
def test_asymmetric_option_margins_and_clamping():
    with gp.pdfplumber.open(os.environ["GEOMETRY_TEST_PDF"]) as pdf:
        page = pdf.pages[0]
        word = next(w for w in page.extract_words() if w["text"] == "4)" and 629 < w["top"] < 631)
        marker = {"word": word, "label": "4", "x1": word["x1"]}
        # 2.36 pt left margin, >100 pt right margin, fractional origin.
        for right in (536.75, page.width + 12):
            bbox = (word["x0"] - 2.36, 619.68, right, 656.26)
            before = gp.render_cropped_image(page, bbox)
            after = gp.render_option_image(page, bbox, marker)
            removed = before.width - after.width
            assert 24 <= removed <= 28
            assert before.crop((removed, 0, before.width, before.height)).tobytes() == after.tobytes()
            assert _ink(after).tobytes() == _ink(before.crop((29, 0, before.width, before.height))).tobytes()


def test_overprinted_hat_requires_image():
    # Q39: the hat overlaps i and sorts before j. Neither is an exponent.
    chars = _geometry_chars("2i^", [1.32, -3.09], size=12, char_width=3.33,
                            tops=[643.51, 643.51, 636.56], sizes=[12, 12, 6.94])
    assert gp.reconstruct_linear_text(chars) is None


def test_decimal_mantissa_with_raised_negative_exponent():
    chars = _geometry_chars("3.2x10–11", [0, -.12, -.12, -.12, 0, -.12, -.08, -.39],
                            size=12, tops=[0] * 6 + [-.67] * 3, sizes=[12] * 6 + [7.8] * 3)
    assert gp.reconstruct_linear_text(chars) == r"$3.2\times 10^{-11}$"


def test_script_spacing_and_word_boundary():
    chars = _geometry_chars("metalmV", [0, 0, 0, 0, 2.04, -0.1], size=12)
    assert gp.reconstruct_linear_text(chars) == "metal mV"
    chars = _geometry_chars("at818", [0, 2.04, 0, 0], size=12,
                            tops=[0, 0, 0, 7, 7], sizes=[12, 12, 12, 7, 7])
    assert gp.reconstruct_linear_text(chars) == "at $8_{18}$"


@pytest.mark.skipif(
    not os.environ.get("GEOMETRY_TEST_PDF"),
    reason="GEOMETRY_TEST_PDF environment variable is not set",
)
def test_parse_geometry_sample_pdf():
    pdf_path = Path(os.environ["GEOMETRY_TEST_PDF"])
    assert pdf_path.is_file(), f"PDF not found: {pdf_path}"

    b64 = base64.b64encode(pdf_path.read_bytes()).decode("ascii")
    headers = (
        {"Authorization": f"Bearer {mineru_app.CLOUD_SECRET}"}
        if mineru_app.CLOUD_SECRET
        else {}
    )

    client = TestClient(mineru_app.app)
    t0 = time.perf_counter()
    resp = client.post("/parse-geometry", json={"pdf_base64": b64}, headers=headers)
    elapsed_s = time.perf_counter() - t0
    resp_mb = len(resp.content) / (1024 * 1024)
    print(f"\n/parse-geometry time: {elapsed_s:.2f}s | response size: {resp_mb:.2f} MB")
    assert resp.status_code == 200, resp.text

    payload = resp.json()
    assert payload["success"] is True

    summary = payload["summary"]
    questions = payload["questions"]
    by_num = {q["num"]: q for q in questions}

    assert summary["question_count"] == 75
    assert len(questions) == 75
    assert summary["answers_parsed"] == 75
    assert summary["missing_numbers"] == []
    assert summary["continued_question_numbers"] == [23, 32, 62]
    assert summary["flagged_question_numbers"] == [28, 46, 50]
    assert by_num[1]["q"] == ""
    assert "\uf024" in by_num[1]["rawStemText"]
    assert by_num[1]["uncertainty"]["level"] == "CRITICAL"
    assert by_num[1]["content_blocks"][0]["value"] == by_num[1]["stem_image"]
    _assert_option_pixels(pdf_path, by_num)
    _assert_boundary_pixels(pdf_path, by_num)
    _assert_pua_review(by_num)
    # Independently read every page-nine key in print order.
    import re
    with gp.pdfplumber.open(pdf_path) as sample:
        keys = re.findall(r"(\d+)\)\s*([1-4])", sample.pages[8].extract_text())
    assert [(q["num"], q["ans"] + 1) for q in questions] == [(int(n), int(v)) for n, v in keys]
    for n in (7, 27, 32, 36, 41, 42, 44, 55, 56, 63, 69):
        assert by_num[n]["q"].strip() and not by_num[n]["stem_image"]
    assert "series with it, the time constant is found to decrease to $τ_{2}$" in by_num[32]["q"]
    assert by_num[32]["q"].endswith("The internal resistance of the inductor is")
    assert "strikes horizontally with a velocity of 100 $ms^{−1}$ and gets" in by_num[42]["q"]
    assert "by the block is (g =10 $ms^{−2}$)" in by_num[42]["q"]
    assert by_num[56]["q"].endswith("glycine exists as:")
    assert all(by_num[56]["optionImages"])
    assert by_num[56]["uncertainty"]["level"] == "CRITICAL"
    assert any(s["code"] == "verify_charge_position" for s in by_num[56]["uncertainty"]["signals"])
    if shutil.which("node"):
        subprocess.run(["node", str(SERVICE_DIR / "test_admin_geometry.cjs")],
                       input=json.dumps(questions), text=True, check=True)

    q60 = by_num[60]
    opt_imgs_60 = q60.get("optionImages", [])
    assert len(opt_imgs_60) == 4
    assert all(img.startswith("data:image/png;base64,") for img in opt_imgs_60)
    assert q60["opts"] == ["Option 1", "Option 2", "Option 3", "Option 4"]
    assert "cytidine" in q60["q"].lower()
    assert "1) C" not in q60["q"]

    for qnum in (1, 28, 43, 46, 48, 50):
        si = by_num[qnum].get("stem_image")
        assert isinstance(si, str) and si.startswith("data:image/png;base64,"), f"Q{qnum} missing stem_image"

    # Q45: figure-only separation with editable stem/options and no duplicated stem or option ink
    q45 = by_num[45]
    assert not q45.get("stem_image")
    assert q45["image"].startswith("data:image/png;base64,")
    assert [b["type"] for b in q45["content_blocks"]] == ["TEXT", "IMAGE"]
    assert q45["content_blocks"][0]["value"] == q45["q"]
    assert q45["content_blocks"][1]["value"] == q45["image"]
    assert "force time graph" in q45["q"]
    assert q45["opts"] == ["zero", "8 Ns", "4 Ns", "2 Ns"]
    assert q45["uncertainty"]["level"] == "OK"
    assert not any(q45.get("optionImages") or [])
    q45_fig = _decode_png(q45["image"])
    assert q45["q"] == ("45. A force time graph for the motion of a body is as shown in figure. "
                        "Change in linear momentum between 0 and 6s is")
    with gp.pdfplumber.open(pdf_path) as sample:
        src = sample.pages[5].to_image(resolution=gp.RENDER_DPI).original
        assert q45_fig.convert("RGB") == src.crop((153, 638, 622, 815))
        for n, y, width, height in [(43, 232, 390, 226), (46, 815, 1035, 151),
                                    (48, 1109, 415, 205), (50, 1459, 500, 206)]:
            actual = _decode_png(by_num[n]["image"]).crop((15, 0, width, height))
            assert actual == src.crop((105, y, 90 + width, y + height)), n
        assert not by_num[41].get("image")
    assert q45_fig.width >= 300 and q45_fig.height >= 100
    assert by_num[46]["rawStemText"].startswith("46. A bomb of mass 6 kg")

    for qnum in (36, 58):
        q_item = by_num[qnum]
        assert len(q_item["opts"]) == 4
        assert all(isinstance(o, str) and o.strip() != "" and not o.startswith("Option ") for o in q_item["opts"])
        assert not any(q_item.get("optionImages") or []), f"Q{qnum} unexpectedly has optionImages"

    assert len(by_num[24]["opts"]) == 4
    assert len(by_num[20]["opts"]) == 4
    assert len(by_num[51]["opts"]) == 4

    q54 = by_num[54]
    assert q54["sourcePages"] == [7]
    assert len(q54["opts"]) == 4
    assert "option_style_differs" in q54["flags"]["info"]

    # 1. ans is 0-based (answer - 1) in normalizer.py and /parse-geometry
    for q in questions:
        if q.get("answer") is not None:
            assert q["ans"] == q["answer"] - 1

    # 2. Known key values from sample paper (1-based answer, 0-based ans)
    expected_keys = {1: 1, 2: 3, 9: 2, 20: 4, 60: 4, 75: 4}
    for qnum, expected_answer in expected_keys.items():
        assert by_num[qnum]["answer"] == expected_answer
        assert by_num[qnum]["ans"] == expected_answer - 1

    # 3. No stem_text contains KEYS or a section header line
    for q in questions:
        stem = q.get("q", "")
        assert "KEYS" not in stem, f"Q{q['num']} stem contains KEYS: {stem}"
        for line in stem.splitlines():
            assert not gp.SECTION_RE.match(line.strip()), f"Q{q['num']} stem contains section header: {line}"

    # 4. Q12 stem_image exists and its region stops above KEYS
    q12_si = by_num[12].get("stem_image")
    assert isinstance(q12_si, str) and q12_si.startswith("data:image/png;base64,")
    assert "KEYS" not in by_num[12]["q"]
    assert "1) 1" not in by_num[12]["q"]

    # 5. Text-first LINEAR assertions
    assert not by_num[14].get("stem_image")
    assert "then $l^{2}$ is" in by_num[14]["q"]
    assert by_num[28]["stem_image"].startswith("data:image/png;base64,")
    assert not any(by_num[28].get("optionImages") or [])
    assert by_num[28]["opts"] == [
        "zero", "BVπ$R^{2}$ /V and M is at higher potential",
        "πRBV and Q is at higher potential", "2RBV and Q is at higher potential",
    ]
    assert all("$q_{A}$" in opt and "$q_{B}$" in opt for opt in by_num[33]["opts"])
    assert by_num[39]["stem_image"].startswith("data:image/png;base64,")
    assert by_num[39]["content_blocks"][0]["type"] == "IMAGE"
    assert by_num[39]["opts"] == ["12 J", "20 J", "32 J", "64 J"]
    assert not by_num[62].get("stem_image")
    assert r"product is $3.2\times 10^{-11}$, is:" in by_num[62]["q"]
    assert by_num[67]["opts"][0] == "$NaH_{2}$$PO_{4}$ + $H_{3}$$PO_{4}$"
    assert by_num[67]["opts"][2].startswith("HCl+")

    assert by_num[22]["stem_image"].startswith("data:image/png;base64,")
    assert not any(by_num[22].get("optionImages") or [])
    assert by_num[22]["opts"] == ["4cosec(2θ)", "4sec θ", "8cosec(2θ)", "2sec θ"]
    assert not by_num[27].get("stem_image")
    assert "place is 3×$10^{−4}$ T and the dip is θ= $tan^{-1}$(4/3)." in by_num[27]["q"]
    assert "length 0.25m placed" in by_num[27]["q"]
    assert by_num[27]["opts"] == ["zero", "1 mV", "5 mV", "10mV"]
    assert "100 km telegraph wire has capacity of 0.02 μF / km, if" in by_num[36]["q"]
    assert "frequency 5 kHZ." in by_num[36]["q"]
    assert not by_num[41].get("stem_image")
    assert "size 10 m × 10 m × 10 m is full" in by_num[41]["q"]
    assert "If g = 10 $ms^{-2}$, the potential energy" in by_num[41]["q"]
    assert by_num[41]["opts"][0] == "5×$10^{7}$J"
    assert by_num[57]["opts"][2] == (
        "it undergoes interconversion between it’s α and β(+) Glucopyranose structures"
    )
    assert all(opt.endswith("$ M") for opt in by_num[62]["opts"])
    for num in (22, 27, 36, 41, 57, 62):
        item = by_num[num]
        for field in item["opts"] + ([] if item.get("stem_image") else [item["q"]]):
            assert "  " not in field
            assert field.count("(") == field.count(")")

    assert not by_num[36].get("stem_image")
    assert not any(by_num[36].get("optionImages") or [])
    assert by_num[36]["opts"] == ["50.7mH", "5.07mH", "0.507mH", "507mH"]

    assert not any(by_num[41].get("optionImages") or [])
    assert [o.replace(" ", "") for o in by_num[41]["opts"]] == ["5×$10^{7}$J", "1×$10^{8}$J", "5×$10^{4}$J", "5×$10^{5}$J"]

    assert not any(by_num[57].get("optionImages") or [])
    assert "α" in by_num[57]["opts"][2] and "β" in by_num[57]["opts"][2]

    assert not any(by_num[58].get("optionImages") or [])
    assert any("$" in o and "_" in o for o in by_num[58]["opts"])

    assert len(by_num[5].get("optionImages") or []) == 4
    assert all(img.startswith("data:image/png;base64,") for img in by_num[5]["optionImages"])
    assert by_num[5]["opts"] == ["Option 1", "Option 2", "Option 3", "Option 4"]

    assert not any(by_num[1].get("optionImages") or [])
    assert by_num[1]["opts"] == ["36", "25", "49", "16"]

    # No PUA or U+FFFD in any text field unless covered by an image
    for q in questions:
        if not q.get("stem_image"):
            assert not gp.has_pua_or_replacement(q.get("q", "")), f"Q{q['num']} text stem has PUA"
        oimgs = q.get("optionImages") or []
        for idx, opt_txt in enumerate(q.get("opts", [])):
            if not (idx < len(oimgs) and oimgs[idx]):
                assert not gp.has_pua_or_replacement(opt_txt), f"Q{q['num']} opt{idx+1} text has PUA"


def _post_pdf(pdf_path: Path):
    b64 = base64.b64encode(pdf_path.read_bytes()).decode("ascii")
    headers = (
        {"Authorization": f"Bearer {mineru_app.CLOUD_SECRET}"}
        if mineru_app.CLOUD_SECRET
        else {}
    )
    client = TestClient(mineru_app.app)
    return client.post("/parse-geometry", json={"pdf_base64": b64}, headers=headers)


BATCH_DIR = Path(
    os.environ.get(
        "GEOMETRY_FIXTURES_DIR",
        r"C:\Users\VIVEK-D\.gemini\antigravity\brain\0880cc70-79af-40c4-badc-4f62fd278d34\scratch\batch_multi_in",
    )
)


@pytest.mark.skipif(not BATCH_DIR.is_dir(), reason="Batch fixtures folder not found")
def test_parse_geometry_questions30_fixture():
    pdf_path = BATCH_DIR / "1793957842_Questions_30.pdf"
    assert pdf_path.is_file(), f"Missing fixture: {pdf_path}"
    resp = _post_pdf(pdf_path)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["success"] is True
    summary = payload["summary"]
    assert summary["question_count"] == 30
    assert summary["answer_key"] == "absent"
    assert summary["flagged_question_numbers"] == []
    by_num = {q["num"]: q for q in payload["questions"]}
    for q in payload["questions"]:
        assert len(q["opts"]) == 4
        assert not q.get("stem_image")
        assert not any(q.get("optionImages") or [])
        assert q["flags"]["review"] == []
    assert by_num[8]["opts"][1] == "A. Revanth Reddy"
    assert by_num[20]["opts"][1] == "A. O. Hume"
    assert by_num[22]["opts"][1] == "C. Rajagopalachari"


@pytest.mark.skipif(not BATCH_DIR.is_dir(), reason="Batch fixtures folder not found")
def test_parse_geometry_tspsc_fixture():
    pdf_path = BATCH_DIR / "1794161941_TSPSC_Practice_Question_Paper.pdf"
    assert pdf_path.is_file(), f"Missing fixture: {pdf_path}"
    resp = _post_pdf(pdf_path)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["success"] is True
    summary = payload["summary"]
    assert summary["question_count"] == 30
    assert summary["answer_key"] == "absent"
    assert summary["flagged_question_numbers"] == []
    by_num = {q["num"]: q for q in payload["questions"]}
    for q in payload["questions"]:
        assert len(q["opts"]) == 4
        assert not any(q.get("optionImages") or [])
        assert q["flags"]["review"] == []
    assert by_num[12]["opts"][1] == "B. R. Ambedkar"
    # The labeled valley is a separate embedded image below editable prose.
    valley = by_num[24]
    assert valley["q"] == "24. Identify the landform shown in the diagram."
    assert not valley.get("visualFallbackStem")
    with gp.pdfplumber.open(pdf_path) as pdf:
        page = next(p for p in pdf.pages if "24. Identify the landform" in p.extract_text())
        src = page.to_image(resolution=gp.RENDER_DPI)
        import math
        box = (int(212.8917 * src.scale), int(362.09765 * src.scale),
               math.ceil(382.384 * src.scale), math.ceil(458.4756 * src.scale))
        assert _decode_png(valley["image"]).convert("RGB") == src.original.crop(box)
    for qnum in (3, 10, 17, 23):
        si = by_num[qnum].get("stem_image")
        assert isinstance(si, str) and si.startswith("data:image/png;base64,"), f"Q{qnum} missing stem_image"


@pytest.mark.skipif(not BATCH_DIR.is_dir(), reason="Batch fixtures folder not found")
def test_parse_geometry_police_fixture():
    pdf_path = BATCH_DIR / "1794038883_police_exam_15_questions_with_answers.pdf"
    assert pdf_path.is_file(), f"Missing fixture: {pdf_path}"
    resp = _post_pdf(pdf_path)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["success"] is True
    summary = payload["summary"]
    assert summary["question_count"] == 15
    assert summary["answers_parsed"] == 15
    assert summary["flagged_question_numbers"] == []


@pytest.mark.skipif(not BATCH_DIR.is_dir(), reason="Batch fixtures folder not found")
@pytest.mark.parametrize(
    "filename, expected_reason",
    [
        ("1793727941_MakeCode-Question-Paper.pdf", "multiple_numbering_sequences_not_supported"),
        ("1794074224_COMPUTER_QUESTION_PAPER.pdf", "multiple_numbering_sequences_not_supported"),
        ("1794241801_MCQS_Workbook.pdf", "two_column_not_supported"),
        ("1794235894_NEET-2026-WITH-WATER-MARK-COMP04.05.2026.pdf", None),
        ("1793883745_PDFGallery_20261105_182651.pdf", None),
    ],
)
def test_parse_geometry_422_fixtures(filename, expected_reason):
    pdf_path = BATCH_DIR / filename
    assert pdf_path.is_file(), f"Missing fixture: {pdf_path}"
    resp = _post_pdf(pdf_path)
    assert resp.status_code == 422, resp.text
    if expected_reason:
        assert expected_reason in resp.json().get("detail", "")


class _FakeRender:
    def __init__(self, img, scale=2.0):
        self.original = img
        self.scale = scale


class _FakePage:
    def __init__(self, *, width=300.0, height=400.0, images=None, lines=None,
                 curves=None, rects=None, chars=None, img=None):
        self.width = width
        self.height = height
        self.images = images or []
        self.lines = lines or []
        self.curves = curves or []
        self.rects = rects or []
        self.chars = chars or []
        self._img = img or Image.new("RGB", (int(width * 2), int(height * 2)), (255, 255, 255))

    def to_image(self, resolution=None):
        return _FakeRender(self._img, scale=2.0)


def _stem_chars(text, *, top=10.0, bottom=22.0):
    chars = _geometry_chars(text, [0.2] * max(0, len(text) - 1), size=10.0, char_width=4.0,
                            tops=[top] * len(text))
    for ch in chars:
        ch["bottom"] = bottom
        ch["x0"] += 20.0
        ch["x1"] += 20.0
    return chars


def test_separate_figure_positive_strips_and_negative_controls():
    opt_boxes = [(20.0, 200.0, 70.0, 220.0), (80.0, 200.0, 130.0, 220.0),
                 (140.0, 200.0, 190.0, 220.0), (200.0, 200.0, 250.0, 220.0)]
    strips = [
        {"x0": 40.0, "x1": 160.0, "top": 40.0, "bottom": 80.0},
        {"x0": 40.0, "x1": 160.0, "top": 80.0, "bottom": 120.0},
    ]
    prose = _stem_chars("1. See figure below")
    page = _FakePage(images=strips, chars=prose)
    res = gp.separate_figure(page, 0.0, 180.0, prose, opt_boxes)
    assert res is not None
    txt, fig = res
    assert "figure" in txt and fig.size == (240, 160)

    # Negative: no-figure prose
    no_fig = _stem_chars("1. Plain text only")
    assert gp.separate_figure(_FakePage(images=strips, chars=no_fig), 0.0, 180.0, no_fig, opt_boxes) is None

    # Negative: PUA or inline math in stem
    pua = _stem_chars("1. See figure \uf024")
    assert gp.separate_figure(_FakePage(images=strips, chars=pua), 0.0, 180.0, pua, opt_boxes) is None

    # Negative: vector drawing in region
    vec_page = _FakePage(images=strips, chars=prose,
                         lines=[{"x0": 50.0, "x1": 90.0, "top": 50.0, "bottom": 60.0}])
    assert gp.separate_figure(vec_page, 0.0, 180.0, prose, opt_boxes) is None

    # Negative: overlaid label inside image box
    lbl = _stem_chars("A", top=60.0, bottom=70.0)
    lbl[0]["x0"], lbl[0]["x1"] = 60.0, 64.0
    lbl_chars = prose + lbl
    assert gp.separate_figure(_FakePage(images=strips, chars=lbl_chars), 0.0, 180.0, prose, opt_boxes) is None

    # Negative: nearby option box overlaps image
    near_opts = [(40.0, 118.0, 90.0, 140.0)] + opt_boxes[1:]
    assert gp.separate_figure(page, 0.0, 180.0, prose, near_opts) is None

    # Negative: multiple disconnected image components
    disconn = [strips[0], {"x0": 40.0, "x1": 160.0, "top": 95.0, "bottom": 130.0}]
    assert gp.separate_figure(_FakePage(images=disconn, chars=prose), 0.0, 180.0, prose, opt_boxes) is None


def test_finish_image_strips_extends_constant_axis_and_rejects_next_ink():
    img = Image.new("RGB", (600, 800), (255, 255, 255))
    # Draw vertical axis at x=100..102 from y=100 to y=240 (50..120 pt at scale 2)
    for y in range(100, 240):
        for x in range(100, 102):
            img.putpixel((x, y), (0, 0, 0))
    strips = [{"x0": 40.0, "x1": 160.0, "top": 50.0, "bottom": 120.0}]
    page = _FakePage(images=strips, img=img)
    ext = gp.finish_image_strips(page, 20.0, 110.0, 125.0)
    assert ext > 120.0

    # Add ink from next question inside the extension band -> must NOT extend
    bad_img = img.copy()
    for x in range(20, 30):
        bad_img.putpixel((x, 230), (0, 0, 0))
    bad_page = _FakePage(images=strips, img=bad_img)
    assert gp.finish_image_strips(bad_page, 20.0, 110.0, 125.0) == 110.0
