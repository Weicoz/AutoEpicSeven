from module.base.button import ButtonWrapper, ClickButton
from module.base.utils import area_offset
from module.logger import logger


def match_route_entry(button: ButtonWrapper, image, prefer_lower: bool | None = None) -> ClickButton | None:
    """Locate an entry and return a snapshot of this frame's click coordinates."""
    candidates = list(button.buttons)
    if prefer_lower is not None:
        # Frame numbers have different meanings between servers. The milestone
        # inserts a row above these entries, so use geometric order as a hint.
        # A rank hint never excludes the other layout, even when OCR is valid.
        candidates.sort(key=lambda candidate: candidate.area[1], reverse=prefer_lower)
    for candidate in candidates:
        if not candidate.match_template_luma(image):
            continue
        # Do not click the shared wrapper: it may still select a different asset
        # from an earlier frame. Freeze the successful candidate's coordinates
        # now; later matching attempts can mutate Button offsets even on failure.
        area = area_offset(candidate.area, candidate._button_offset)
        bx1, by1, bx2, by2 = candidate.button
        if hasattr(image, "shape") and len(image.shape) >= 2:
            height, width = image.shape[:2]
            bx1 = max(0, min(int(bx1), width - 1))
            by1 = max(0, min(int(by1), height - 1))
            bx2 = max(bx1 + 1, min(int(bx2), width))
            by2 = max(by1 + 1, min(int(by2), height))
        click = ClickButton(area=area, button=(bx1, by1, bx2, by2), name=button.name)
        logger.info(f"UI route entry matched: {button.name}, asset={candidate.file}, button={click.button}")
        return click
    return None
