"""Compare Walmart ver. of iLovePDF's output before and after a Pillow upgrade (12 -> 13).

The same generated test files (pictures in every accepted format, plus PDFs) go through
every backend step that touches Pillow: the upload check, page info, thumbnails, the
images ZIP export (with rotation) and the merged PDF export. It runs once with the base
branch's code and requirements and once with the upgrade branch's, then compares the
outputs pixel by pixel. Merged PDFs are compared page by page as rendered pictures.

Uploading a .webp and exporting it to PDF already fails on main (PyMuPDF can't read
WebP); the report lists it as "same error on both".

Quick start on Windows (cmd), from the repo root, with Python 3.12+ and git on PATH:

    git fetch origin
    python tests\\compare_pillow_upgrade.py

That one command:
  1. checks out main and fix/security-deps-2026-12 into %TEMP%\\pillow-compare-ilovepdf (git worktree),
  2. makes a venv for each and runs pip install -r backend\\requirements.txt,
  3. generates the test files (nothing large is stored in the repo),
  4. runs every step on both sides and writes report.md next to them.

--base / --head pick the refs, --workdir picks the folder. Pieces can also be run alone:
    python compare_pillow_upgrade.py gen   INPUT_DIR
    <venv python> compare_pillow_upgrade.py run --app REPO\\backend --inputs INPUT_DIR --out OUT_DIR
    python compare_pillow_upgrade.py compare OUT_A OUT_B --report report.md
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import uuid
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve()


# --------------------------------------------------------------------------- gen
def gen(out_dir: Path):
    import numpy as np
    from PIL import Image

    out_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(1234)

    def gradient(w, h):
        x = np.linspace(0, 255, w)[None, :].repeat(h, 0)
        y = np.linspace(0, 255, h)[:, None].repeat(w, 1)
        return np.stack([x, y, 255 - x * 0.5 - y * 0.5], -1).astype(np.uint8)

    def photo(w, h):
        base = gradient(w, h).astype(np.int16)
        noise = rng.integers(-40, 40, (h, w, 3))
        yy, xx = np.mgrid[0:h, 0:w]
        circle = ((xx - w * 0.4) ** 2 + (yy - h * 0.5) ** 2) < (min(w, h) * 0.3) ** 2
        base[circle] = [220, 80, 40]
        return np.clip(base + noise, 0, 255).astype(np.uint8)

    def sprite_rgba(w, h, shift=0):
        a = np.zeros((h, w, 4), np.uint8)
        yy, xx = np.mgrid[0:h, 0:w]
        d = np.sqrt((xx - w / 2 - shift) ** 2 + (yy - h / 2) ** 2)
        r = min(w, h) * 0.35
        a[..., 0] = 30 + shift * 10 % 200
        a[..., 1] = 160
        a[..., 2] = 220
        a[..., 3] = np.clip((r - d) * 40, 0, 255).astype(np.uint8)  # soft edge
        a[(d < r * 0.3)] = [0, 0, 0, 255]  # black core, like an outline colour
        return a

    files = {}

    def save(name, img, **kw):
        img.save(out_dir / name, **kw)
        files[name] = img.mode

    save("rgb_gradient.png", Image.fromarray(gradient(640, 480)))
    rgba = Image.fromarray(sprite_rgba(320, 240))
    save("rgba_soft_alpha.png", rgba)
    save("gray.png", Image.fromarray(photo(300, 200)).convert("L"))
    save("gray_alpha.png", Image.fromarray(sprite_rgba(200, 200)).convert("LA"))
    pal = Image.fromarray(photo(200, 150)).quantize(64)
    pal.info["transparency"] = 0
    save("palette_transparent.png", pal, transparency=0)
    save("png16.png", Image.fromarray((gradient(256, 128)[..., 0].astype(np.uint16) * 257)))
    save("tiny_1x1.png", Image.new("RGBA", (1, 1), (255, 0, 0, 128)))
    save("tiny_3x2.png", Image.fromarray(photo(3, 2)))
    save("large_3000x2000.jpg", Image.fromarray(photo(3000, 2000)), quality=90)
    save("photo.jpg", Image.fromarray(photo(800, 600)), quality=90)
    save("photo_progressive.jpg", Image.fromarray(photo(640, 480)), quality=85, progressive=True)
    save("gray.jpg", Image.fromarray(photo(400, 300)).convert("L"), quality=90)
    save("cmyk.jpg", Image.fromarray(photo(400, 300)).convert("CMYK"), quality=90)
    for orient in (3, 6, 8):
        exif = Image.Exif()
        exif[0x0112] = orient
        save(f"exif_orientation_{orient}.jpg", Image.fromarray(photo(320, 200)), quality=90, exif=exif)
    save("bmp24.bmp", Image.fromarray(photo(300, 200)))
    save("bmp32_alpha.bmp", Image.fromarray(sprite_rgba(160, 120)))
    save("bmp8_palette.bmp", Image.fromarray(photo(200, 100)).quantize(200))
    save("still_lossy.webp", Image.fromarray(photo(400, 300)), quality=80)
    save("jpeg_ext.jpeg", Image.fromarray(photo(200, 150)), quality=90)
    save("still_lossless_alpha.webp", rgba, lossless=True)
    save("tiff_rgb.tif", Image.fromarray(photo(300, 200)))

    frames = [Image.fromarray(sprite_rgba(96, 96, shift=s)) for s in range(-15, 16, 5)]
    save("anim_transparent.gif", frames[0], save_all=True, append_images=frames[1:],
         duration=[80, 120, 40, 200, 100, 0, 60], loop=0, disposal=2)
    opaque = [Image.fromarray(photo(120, 90)) for _ in range(5)]
    save("anim_opaque.gif", opaque[0], save_all=True, append_images=opaque[1:], duration=100, loop=3)
    save("anim_alpha.webp", frames[0], save_all=True, append_images=frames[1:],
         duration=[80, 120, 40, 200, 100, 70, 60], loop=0, lossless=True)
    save("anim_lossy.webp", opaque[0], save_all=True, append_images=opaque[1:], duration=90, quality=70)
    save("single_frame.gif", Image.fromarray(photo(100, 80)))

    # Sprite sheets for panel detection and slicing
    sheet = Image.new("RGB", (4 * 110 + 10, 2 * 130 + 10), "white")
    for i in range(8):
        r, c = divmod(i, 4)
        x, y = 10 + c * 110, 10 + r * 130
        panel = Image.new("RGB", (100, 120), (240, 240, 240))
        sp = Image.fromarray(sprite_rgba(60, 60 + i * 5, shift=i - 4))
        panel.paste(sp, (20, 120 - sp.height - 2), sp)
        sheet.paste(panel, (x, y))
        sheet.paste(Image.new("RGB", (100, 2), (20, 20, 20)), (x, y))  # outline top
    save("sheet_panels.png", sheet)
    tsheet = Image.new("RGBA", (5 * 90, 100), (0, 0, 0, 0))
    for i in range(5):
        sp = Image.fromarray(sprite_rgba(70, 80, shift=i - 2))
        tsheet.paste(sp, (10 + i * 90, 10), sp)
        tsheet.paste(Image.new("RGBA", (6, 6), (255, 255, 0, 255)), (72 + i * 90, 8))  # small detached piece
    save("sheet_transparent.png", tsheet)


    (out_dir / "not_an_image.png").write_bytes(b"this is plain text, not a picture\n" * 10)
    data = (out_dir / "photo.jpg").read_bytes()
    (out_dir / "truncated.jpg").write_bytes(data[: len(data) // 2])
    # PDFs: one drawn with PyMuPDF (text and vector shapes), one built from pictures
    import fitz
    doc = fitz.open()
    for i, (w, h) in enumerate([(595, 842), (842, 595), (300, 300)]):
        page = doc.new_page(width=w, height=h)
        page.insert_text((40, 60), f"Page {i + 1} test text", fontsize=24)
        page.draw_rect(fitz.Rect(40, 100, 240, 220), color=(1, 0, 0), fill=(0.2, 0.4, 0.9))
        page.insert_image(fitz.Rect(40, 230, 200, 350), filename=str(out_dir / "rgba_soft_alpha.png"))
    doc[2].set_rotation(90)
    doc.save(str(out_dir / "vector_3pages.pdf"))
    doc.close()
    Image.fromarray(photo(400, 300)).save(out_dir / "pictures_2pages.pdf", save_all=True,
                                          append_images=[Image.fromarray(gradient(300, 400))])
    print(f"Generated {len(list(out_dir.glob('*.*')))} test files in {out_dir}")


# --------------------------------------------------------------------------- run
ALLOWED = {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".bmp"}  # same list as the upload endpoint


def run(backend: Path, inputs: Path, out: Path):
    sys.path.insert(0, str(backend))
    import PIL
    import fitz
    from fastapi import HTTPException
    from app.services.pdf_service import PDFService
    from app.api.endpoints.documents import _validate_file_content

    out.mkdir(parents=True, exist_ok=True)
    results = {"pillow": PIL.__version__, "pymupdf": fitz.VersionBind, "cases": {}}

    def case(name, fn):
        t = time.time()
        try:
            meta = fn() or {}
            results["cases"][name] = {"ok": True, "meta": meta}
        except Exception as e:
            detail = e.detail if isinstance(e, HTTPException) else None
            results["cases"][name] = {"ok": False, "error": f"{type(e).__name__}: {detail or e}",
                                      "trace": traceback.format_exc()[-600:]}
        results["cases"][name]["seconds"] = round(time.time() - t, 2)

    # A throwaway workspace laid out like the app's: uploads/ with server-style UUID names
    ws = Path(tempfile.mkdtemp(prefix="pillow-compare-ws-"))
    (ws / "uploads").mkdir()
    (ws / "thumbnails").mkdir()
    saved = {}
    for p in sorted(inputs.iterdir()):
        if not p.is_file():
            continue
        if p.suffix.lower() not in ALLOWED:
            results["cases"][f"upload/{p.name}"] = {"ok": False, "error": "rejected by file extension (no Pillow involved)"}
            continue
        name = f"{uuid.uuid5(uuid.NAMESPACE_URL, p.name)}{p.suffix.lower()}"
        shutil.copy(p, ws / "uploads" / name)
        saved[p.name] = name

    def rasterize_pdf(pdf: Path, dest: Path):
        """Page count and sizes go in the metadata; each page becomes a PNG to compare."""
        dest.mkdir(parents=True, exist_ok=True)
        doc = fitz.open(pdf)
        pages = []
        for i, page in enumerate(doc):
            pages.append([round(page.rect.width, 2), round(page.rect.height, 2), page.rotation])
            page.get_pixmap(dpi=72).save(str(dest / f"page_{i + 1:03d}.png"))
        doc.close()
        return pages

    for orig, name in saved.items():
        path = ws / "uploads" / name
        # 1. Upload check (Pillow verify) and page info
        def upload(path=path):
            _validate_file_content(path.read_bytes(), path.suffix.lower())
            return PDFService.get_document_info(path)
        case(f"upload/{orig}", upload)
        if not results["cases"][f"upload/{orig}"]["ok"]:
            continue
        pages = results["cases"][f"upload/{orig}"]["meta"]["page_count"]
        # 2. Thumbnails, every page
        for i in range(pages):
            def thumb(path=path, i=i, orig=orig):
                d = out / "thumbnail"
                d.mkdir(parents=True, exist_ok=True)
                target = ws / "thumbnails" / f"{path.name}_p{i}.png"
                PDFService.render_thumbnail(path, i, target)
                shutil.copy(target, d / f"{orig}_p{i}.png")
            case(f"thumbnail/{orig}/p{i}", thumb)
        # 3. Images ZIP and merged PDF, every page at each rotation
        for rot in (0, 90, 180, 270):
            nodes = [{"saved_name": name, "page_index": i, "rotation": rot} for i in range(pages)]

            def zip_(nodes=nodes, key=f"{orig}/rot{rot}"):
                zp = PDFService.compile_images_zip(ws, nodes)
                d = out / "zip" / key
                d.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(zp) as z:
                    z.extractall(d)
                    return {"files": sorted(z.namelist())}
            case(f"zip/{orig}/rot{rot}", zip_)

            def pdf(nodes=nodes, key=f"{orig}/rot{rot}"):
                return {"pages": rasterize_pdf(PDFService.compile_pdf(ws, nodes), out / "pdf" / key)}
            case(f"pdf/{orig}/rot{rot}", pdf)

    # 4. Everything that uploads fine, merged in one go (the usual "combine" flow)
    ok = [n for o, n in saved.items() if results["cases"][f"upload/{o}"]["ok"] and not o.endswith(".webp")]
    nodes = [{"saved_name": n, "page_index": 0, "rotation": (i % 4) * 90} for i, n in enumerate(ok)]
    case("pdf/all_except_webp_mixed_rotation", lambda: {"pages": rasterize_pdf(PDFService.compile_pdf(ws, nodes), out / "pdf" / "all_mixed")})

    def zip_all():
        zp = PDFService.compile_images_zip(ws, nodes)
        with zipfile.ZipFile(zp) as z:
            z.extractall(out / "zip" / "all_mixed")
            return {"files": sorted(z.namelist())}
    case("zip/all_except_webp_mixed_rotation", zip_all)

    shutil.rmtree(ws, ignore_errors=True)
    (out / "results.json").write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8")
    bad = sum(not c["ok"] for c in results["cases"].values())
    print(f"Pillow {results['pillow']}: {len(results['cases'])} cases, {bad} raised an error or were rejected -> {out}")


# --------------------------------------------------------------------------- compare
def load_frames(path: Path):
    """Decode every frame to RGBA, with per-frame duration, using one Pillow for both sides."""
    from PIL import Image, ImageSequence
    with Image.open(path) as im:
        info = {"format": im.format, "mode": im.mode, "size": im.size,
                "n_frames": getattr(im, "n_frames", 1), "loop": im.info.get("loop")}
        frames, durations = [], []
        for f in ImageSequence.Iterator(im):
            frames.append(f.convert("RGBA"))
            durations.append(f.info.get("duration"))
    info["durations"] = durations
    return info, frames


def pixel_diff(a, b):
    import numpy as np
    if a.size != b.size:
        return {"size_a": a.size, "size_b": b.size}
    x = np.asarray(a, dtype=np.int16)
    y = np.asarray(b, dtype=np.int16)
    d = np.abs(x - y)
    changed = (d.max(axis=-1) > 0).mean()
    return {"max": int(d.max()), "mean": float(d.mean()), "changed_pixels": float(changed)}


def compare_image_file(pa: Path, pb: Path):
    if pa.read_bytes() == pb.read_bytes():
        return None, "identical bytes"
    ia, fa = load_frames(pa)
    ib, fb = load_frames(pb)
    problems = []
    for k in ("format", "mode", "size", "n_frames", "loop", "durations"):
        if ia[k] != ib[k]:
            problems.append(f"{k}: {ia[k]} -> {ib[k]}")
    worst = {"max": 0, "mean": 0.0, "changed_pixels": 0.0}
    for x, y in zip(fa, fb):
        d = pixel_diff(x, y)
        if "size_a" in d:
            problems.append(f"frame size {d['size_a']} -> {d['size_b']}")
            break
        for k in worst:
            worst[k] = max(worst[k], d[k])
    if worst["max"] > 0:
        problems.append(f"pixels: max {worst['max']}, mean {worst['mean']:.3f}, "
                        f"changed {worst['changed_pixels'] * 100:.2f}%")
    return (problems or None), worst


def _norm(text):
    # Object addresses in error messages change on every run
    text = re.sub(r" at 0x[0-9a-fA-F]+", " at 0x...", text or "")
    # The throwaway workspace has a new random folder name on every run
    return re.sub(r"pillow-compare-ws-[^/\\\\]+", "pillow-compare-ws-...", text)


def compare(a: Path, b: Path, report: Path):
    ra = json.loads((a / "results.json").read_text(encoding="utf-8"))
    rb = json.loads((b / "results.json").read_text(encoding="utf-8"))
    rows, same = [], 0
    names = sorted(set(ra["cases"]) | set(rb["cases"]))
    for name in names:
        ca, cb = ra["cases"].get(name), rb["cases"].get(name)
        if ca is None or cb is None:
            rows.append((name, "only ran on one side", ""))
            continue
        if ca["ok"] != cb["ok"] or (not ca["ok"] and _norm(ca["error"]) != _norm(cb["error"])):
            rows.append((name, "error differs", f"A: {ca.get('error', 'ok')} / B: {cb.get('error', 'ok')}"))
            continue
        if not ca["ok"]:
            rows.append((name, "same error on both", _norm(ca["error"])))
            continue
        if json.dumps(ca["meta"], sort_keys=True) != json.dumps(cb["meta"], sort_keys=True):
            rows.append((name, "metadata differs", f"A: {json.dumps(ca['meta'])[:300]} / B: {json.dumps(cb['meta'])[:300]}"))
        else:
            same += 1
    # Output files
    files_a = {p.relative_to(a) for p in a.rglob("*") if p.is_file() and p.name != "results.json" and p.suffix != ".pdf"}
    files_b = {p.relative_to(b) for p in b.rglob("*") if p.is_file() and p.name != "results.json" and p.suffix != ".pdf"}
    for rel in sorted(files_a ^ files_b):
        rows.append((str(rel).replace("\\", "/"), "file only on one side", "A" if rel in files_a else "B"))
    file_same = 0
    for rel in sorted(files_a & files_b):
        problems, worst = compare_image_file(a / rel, b / rel)
        key = str(rel).replace("\\", "/")
        if not problems:
            file_same += 1
            continue
        rows.append((key, "output differs", "; ".join(problems)))

    lines = [f"# Pillow upgrade comparison: Walmart ver. of iLovePDF", "",
             f"- A: Pillow {ra['pillow']}, PyMuPDF {ra.get('pymupdf')}  ({a})",
             f"- B: Pillow {rb['pillow']}, PyMuPDF {rb.get('pymupdf')}  ({b})",
             f"- Cases: {len(names)}, metadata identical: {same}",
             f"- Output files compared: {len(files_a & files_b)}, identical pixels: {file_same}",
             ""]
    if rows:
        lines += ["| Case / file | Result | Detail |", "|---|---|---|"]
        lines += [f"| {n} | {r} | {d.replace('|', '/')} |" for n, r, d in rows]
    else:
        lines.append("No differences.")
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return rows


# --------------------------------------------------------------------------- all
def venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def sh(cmd, **kw):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def resolve_ref(repo: Path, ref: str) -> str:
    for cand in (ref, f"origin/{ref}"):
        if subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "-q", cand + "^{commit}"],
                          capture_output=True).returncode == 0:
            return cand
    sys.exit(f"Can't find {ref} (run git fetch origin first)")


def run_all(args):
    repo = HERE.parent.parent
    work = Path(args.workdir or Path(tempfile.gettempdir()) / "pillow-compare-ilovepdf")
    work.mkdir(parents=True, exist_ok=True)
    sides = {}
    for label, ref in (("A", args.base), ("B", args.head)):
        tree = work / f"tree_{label}"
        if not tree.exists():
            sh(["git", "-C", repo, "worktree", "add", "--detach", tree, resolve_ref(repo, ref)])
        venv = work / f"venv_{label}"
        if not venv_python(venv).exists():
            sh([sys.executable, "-m", "venv", venv])
            sh([venv_python(venv), "-m", "pip", "install", "-q", "-r", tree / "backend" / "requirements.txt"])
            # numpy is only for this script (generating pictures, measuring differences)
            sh([venv_python(venv), "-m", "pip", "install", "-q", "numpy"])
        sides[label] = (tree, venv)
    inputs = work / "inputs"
    if not inputs.exists():
        sh([venv_python(sides["A"][1]), HERE, "gen", inputs])
    for label, (tree, venv) in sides.items():
        out = work / f"out_{label}"
        shutil.rmtree(out, ignore_errors=True)
        sh([venv_python(venv), HERE, "run", "--app", tree / "backend", "--inputs", inputs, "--out", out])
    # Decode both sides' outputs with the same Pillow (the head side's)
    sh([venv_python(sides["B"][1]), HERE, "compare", work / "out_A", work / "out_B", "--report", work / "report.md"])
    print(f"\nReport: {work / 'report.md'}")
    print(f"Clean up later with: git worktree remove {work / 'tree_A'} and {work / 'tree_B'}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base", default="main")
    p.add_argument("--head", default="fix/security-deps-2026-12")
    p.add_argument("--workdir")
    sub = p.add_subparsers(dest="cmd")
    g = sub.add_parser("gen")
    g.add_argument("out", type=Path)
    r = sub.add_parser("run")
    r.add_argument("--app", type=Path, required=True, help="the repo's backend folder")
    r.add_argument("--inputs", type=Path, required=True)
    r.add_argument("--out", type=Path, required=True)
    c = sub.add_parser("compare")
    c.add_argument("a", type=Path)
    c.add_argument("b", type=Path)
    c.add_argument("--report", type=Path, default=Path("report.md"))
    args = p.parse_args()
    if args.cmd == "gen":
        gen(args.out.resolve())
    elif args.cmd == "run":
        run(args.app.resolve(), args.inputs.resolve(), args.out.resolve())
    elif args.cmd == "compare":
        compare(args.a.resolve(), args.b.resolve(), args.report.resolve())
    else:
        run_all(args)


if __name__ == "__main__":
    main()
