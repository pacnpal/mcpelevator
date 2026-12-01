"""Run against a local console with a running server.

uv run --with playwright python scripts/check-sticky-anchors.py BASE_URL
"""

import re
import sys

from playwright.sync_api import Locator, Page, sync_playwright


def assert_uncovered(target: Locator) -> None:
    """Read hit targets without scrolling them into view."""
    target.wait_for()
    boxes = target.evaluate("""async target => {
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));

        const {top, bottom, left, width, height} = target.getBoundingClientRect();
        const hit = document.elementFromPoint(left + width / 2, top + height / 2);
        return {top, bottom, header: document.querySelector('header').getBoundingClientRect().bottom,
                viewport: innerHeight, hittable: target.contains(hit)};
    }""")
    assert (
        boxes["top"] >= boxes["header"] - 1
        and boxes["bottom"] <= boxes["viewport"]
        and boxes["hittable"]
    ), f"{target} is covered: {boxes}"


def check_connect(page: Page, base_url: str) -> None:
    page.goto(base_url)
    servers = page.get_by_role("table", name="Servers")
    running = servers.get_by_role("row").filter(has=page.get_by_text("Running", exact=True)).first
    running.get_by_role("link").first.click()
    page.get_by_role("link", name="Connect", exact=True).click()
    page.wait_for_url("**#connect")
    endpoints = page.locator("#connect")
    assert_uncovered(endpoints.get_by_role("heading", name="Endpoints", exact=True))
    assert_uncovered(endpoints.get_by_text(re.compile(r"^https?://\S+/s/\S+/mcp$")).first)
    assert_uncovered(endpoints.get_by_role("button", name="Copy MCP URL", exact=True).first)


def check_sso(page: Page, base_url: str, fragment: str, title: str) -> None:
    page.goto(base_url + "/sso#" + fragment)
    heading = page.get_by_role("heading", name=title, exact=True)
    assert_uncovered(heading)
    gap = heading.evaluate("""heading => heading.getBoundingClientRect().top
        - document.querySelector('header').getBoundingClientRect().bottom""")
    assert gap < heading.bounding_box()["height"], f"Extra blank space above {title}: {gap}px"


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        base_url = sys.argv[1].rstrip("/")
        for width, height in [(390, 844), (360, 800), (768, 900), (1440, 960)]:
            page = browser.new_page(viewport={"width": width, "height": height}, reduced_motion="reduce")
            check_connect(page, base_url)
            check_sso(page, base_url, "provider", "Provider")
            check_sso(page, base_url, "register", "Register at the provider")
            print(f"{width}×{height}: Connect, SSO Provider and Register passed")
            page.close()
        browser.close()
