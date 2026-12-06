"""Browser test: the panel can be widened by dragging the strip beside it."""
import pytest
from playwright.sync_api import expect

from test_review_flow import make_review, open_review, server  # noqa: F401  (server is a fixture)

pytestmark = [pytest.mark.e2e, pytest.mark.latex]


def panel_width(page):
    return page.locator(".panel").bounding_box()["width"]


def test_dragging_the_gutter_resizes_the_panel_and_is_remembered(page, server, tmp_path):
    page.set_viewport_size({"width": 1400, "height": 900})
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    start = panel_width(page)
    assert abs(start - 420) < 2

    gutter = page.locator("[data-testid=panel-gutter]")
    g = gutter.bounding_box()
    x, y = g["x"] + g["width"] / 2, g["y"] + 200
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x - 150, y, steps=5)
    page.mouse.up()
    assert abs(panel_width(page) - 570) < 4
    # Nothing of the drag is left behind: the cursor is the page's own again.
    expect(page.locator("[data-testid=drag-shield]")).to_have_count(0)
    assert page.evaluate("() => getComputedStyle(document.body).cursor") == "auto"

    # A release that never arrives (let go outside the window): the next move, with no
    # button down, ends the drag.
    g = gutter.bounding_box()
    page.mouse.move(g["x"] + 3, y)
    page.mouse.down()
    page.mouse.move(g["x"] - 40, y, steps=3)
    expect(page.locator("[data-testid=drag-shield]")).to_have_count(1)
    page.evaluate("""([x, y]) => window.dispatchEvent(new PointerEvent('pointermove', {clientX: x, clientY: y, buttons: 0, bubbles: true}))""", [g["x"] - 60, y])
    expect(page.locator("[data-testid=drag-shield]")).to_have_count(0)
    page.mouse.up()
    page.locator("[data-testid=panel-gutter]").dblclick()
    assert abs(panel_width(page) - 420) < 2
    before = panel_width(page)
    g = gutter.bounding_box()
    page.mouse.move(g["x"] + 3, y)
    page.mouse.down()
    page.mouse.move(g["x"] + 3 - 150, y, steps=5)
    page.mouse.up()
    assert abs(panel_width(page) - before - 150) < 4

    # The document cannot be squeezed below its minimum.
    g = gutter.bounding_box()
    page.mouse.move(g["x"] + 3, y)
    page.mouse.down()
    page.mouse.move(20, y, steps=5)
    page.mouse.up()
    assert panel_width(page) <= 1400 - 360 - 6 + 2

    # Kept across a reload.
    kept = panel_width(page)
    page.reload()
    expect(page.locator(".pdfview.active .region").first).to_be_visible(timeout=60_000)
    assert abs(panel_width(page) - kept) < 2

    gutter.dblclick()
    assert abs(panel_width(page) - 420) < 2
