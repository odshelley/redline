"""Browser test: resting on a reference to an equation shows the typeset equation."""
import pytest
from playwright.sync_api import expect

from test_review_flow import item, make_review, open_review, server  # noqa: F401  (server is a fixture)
from test_threads_flow import api

pytestmark = [pytest.mark.e2e, pytest.mark.latex]


def test_hovering_an_equation_reference_in_a_reply_shows_the_equation(page, server, tmp_path):
    store, key = make_review(tmp_path)
    open_review(page, server, key)
    item(page, "A1").click()
    box = item(page, "A1").locator("[data-testid=comment-box]")
    box.fill("Which equation?")
    item(page, "A1").locator("[data-testid=comment-send]").click()
    api(server, key, "/threads/c:A1/messages", author="claude", text="It is \\eqref{eq:one}, and Theorem \\ref{thm:main} uses it.")
    answer = item(page, "A1").locator(".msg[data-author=claude]")
    eq = answer.locator("a.ref[data-label='eq:one']")
    expect(eq).to_have_text("(1)")

    tip = page.locator(".eq-preview")
    expect(tip).to_be_hidden()
    eq.hover()
    expect(tip).to_be_visible()
    canvas = tip.locator("canvas")
    expect(canvas).to_have_count(1)
    size = canvas.bounding_box()
    assert size["width"] > 150 and size["height"] > 30  # a two-line display, not a sliver
    # The crop is ink on white, not a blank canvas.
    inked = canvas.evaluate("""c => { const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
        let n = 0; for (let i = 0; i < d.length; i += 4) if (d[i] < 128) n++; return n; }""")
    assert inked > 200

    page.mouse.move(5, 5)
    expect(tip).to_be_hidden()

    # A theorem is not an equation: no preview.
    answer.locator("a.ref[data-label='thm:main']").hover()
    page.wait_for_timeout(600)
    expect(tip).to_be_hidden()
