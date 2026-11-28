"""
Qt-free helpers for picture clues.

Optional columns on any board sheet (and on the Final Jeopardy sheet):

  Image         a picture shown with (or instead of) the question text
  Reveal Image  a picture shown when the answer is revealed
  Silhouette    "yes" -> Image is shown as a black silhouette until the
                reveal (needs a PNG with a transparent background)

Paths are relative to the workbook's folder, e.g. pictures/pikachu.png
(absolute paths work too). A bare file name like pikachu.png is also
looked for in a "pictures" folder next to the workbook.
"""

import os


YES_VALUES = {"y", "yes", "true", "1", "x"}


def blank(value):

    return value is None or (isinstance(value, float) and value != value)



def cell_text(value):

    if blank(value):
        return ""

    if isinstance(value, float) and value.is_integer():
        return str(int(value))

    return str(value).strip()



def is_yes(value):

    if blank(value):
        return False

    if isinstance(value, bool):
        return value

    if isinstance(value, (int, float)):
        return value == 1

    return str(value).strip().lower() in YES_VALUES



def resolve_path(value, base_dir):
    """Turn a cell value into a file path (it may not exist -- the caller
    checks that)."""

    value = value.strip().strip('"').strip("'")
    value = os.path.expanduser(value.replace("\\", "/"))

    if os.path.isabs(value):
        return os.path.normpath(value)

    candidates = [os.path.join(base_dir, value)]

    if "/" not in value:
        candidates.append(os.path.join(base_dir, "pictures", value))

    for candidate in candidates:
        if os.path.exists(candidate):
            return os.path.normpath(candidate)

    return os.path.normpath(candidates[0])



def _lookup(row, name):

    for key in row.index:
        if str(key).strip().lower() == name:
            return row[key]

    return None



def media_from_row(row, base_dir):
    """Read the optional picture columns from one worksheet row."""

    image = cell_text(_lookup(row, "image"))
    reveal = cell_text(_lookup(row, "reveal image"))
    silhouette = is_yes(_lookup(row, "silhouette"))

    return {
        "image": resolve_path(image, base_dir) if image else None,
        "image_name": image,
        "reveal_image": resolve_path(reveal, base_dir) if reveal else None,
        "reveal_name": reveal,
        "silhouette": bool(silhouette and image),
    }



def scan_media(frames, base_dir, check_alpha=None):
    """Look through every row of every sheet and describe anything that
    would break a picture clue. Returns a list of readable problems.

    `check_alpha(path)` (optional) should return True if the picture has a
    transparent background; it's used to warn about silhouettes that would
    come out as a solid black box.
    """

    problems = []

    for sheet, frame in frames.items():

        for index, (_, row) in enumerate(frame.iterrows(), start=2):

            question = cell_text(_lookup(row, "question"))
            answer = cell_text(_lookup(row, "answer"))
            media = media_from_row(row, base_dir)

            if not (question or answer or media["image_name"]):
                continue   # a blank row

            where = f"{sheet}, row {index}"

            if not question and not media["image_name"]:
                problems.append(f"{where}: no Question and no Image")

            for label, path, name in (
                ("Image", media["image"], media["image_name"]),
                ("Reveal Image", media["reveal_image"], media["reveal_name"]),
            ):
                if path and not os.path.isfile(path):
                    problems.append(f"{where}: {label} not found ({name})")

            if (
                media["silhouette"]
                and media["image"]
                and os.path.isfile(media["image"])
                and check_alpha is not None
                and not check_alpha(media["image"])
            ):
                problems.append(
                    f"{where}: Silhouette is on, but {media['image_name']} has "
                    f"no transparent background, so it will be a solid black box"
                )

    return problems
