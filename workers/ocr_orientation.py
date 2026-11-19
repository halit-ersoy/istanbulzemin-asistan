"""OCR orientation recovery with boxes mapped back to the original image.

The helper is dependency-free. Image rotation is provided by the OCR runtime.
"""
def confidence_score(lines, threshold=0.5):
    return sum(len(text.strip()) * float(score) for _, text, score in lines or [] if score >= threshold)


def restore_box(box, clockwise, width, height):
    def point(x, y):
        if clockwise == 90:
            return [y, height-x]
        if clockwise == 180:
            return [width-x, height-y]
        if clockwise == 270:
            return [width-y, x]
        return [x, y]
    points = [point(float(x), float(y)) for x,y in box]
    # Docling consumes corners 0 and 2 as top-left/bottom-right.
    left, right = min(x for x,y in points), max(x for x,y in points)
    top, bottom = min(y for x,y in points), max(y for x,y in points)
    return [[left,top],[right,top],[right,bottom],[left,bottom]]


def read_oriented(image, read_once, threshold=0.5):
    original = read_once(image) or []
    best, score, rotation = original, confidence_score(original,threshold), 0
    # Retry empty as well as low-confidence results. Upstream skips empty reads.
    confident = [line for line in original if line[2] >= threshold]
    if len(confident) >= 3 and len(confident) >= .8 * len(original) and score >= 40:
        return original, 0
    width,height=image.size
    for turn in (90,180,270):
        rotated=image.rotate(-turn,expand=True)
        try:
            lines=read_once(rotated) or []
            candidate=confidence_score(lines,threshold)
            if candidate > score:
                best=[(restore_box(box,turn,width,height),text,confidence) for box,text,confidence in lines]
                score,rotation=candidate,turn
        finally:
            rotated.close()
    return best,rotation
