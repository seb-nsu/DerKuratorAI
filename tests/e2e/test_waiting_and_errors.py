"""Waiting and failing: a refused approval and a failed what-if keep what was typed, and a long wait gets a hint."""
from __future__ import annotations

import re

import pytest
from playwright.sync_api import expect

from tests.e2e.ui import inbox_row, select_row, submit_proposal

pytestmark = pytest.mark.e2e

PMO, SECOND_PMO = "PMO-ADMIN", "PMO-DEPUTY"


def test_a_refused_approval_keeps_the_dialog_and_the_comment(open_page):
    request = "Increase the budget of Tariff Invoicing Overhaul (PRJ-DEMO-1007) by 4 %"
    submit_proposal(open_page("Rowan Ellis"), request)
    first, second = open_page(PMO), open_page(SECOND_PMO)
    for page in (first, second):
        page.goto("/approvals")
        select_row(inbox_row(page, request))
    first.get_by_label("Comment (required for a rejection)").fill("Checked with finance.")
    first.get_by_role("button", name=re.compile(r"^Approve & apply")).click()
    dialog = first.get_by_role("dialog")
    expect(dialog).to_be_visible()

    second.get_by_label("Comment (required for a rejection)").fill("Not in this quarter's budget.")
    second.get_by_role("button", name="Reject", exact=True).click()
    expect(inbox_row(second, request)).to_have_count(0)

    dialog.get_by_role("button", name="Confirm: approve & apply").click()
    expect(first.get_by_role("alert").first).to_be_visible()
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Cancel").click()
    expect(first.get_by_label("Comment (required for a rejection)")).to_have_value("Checked with finance.")


def test_a_failed_what_if_keeps_its_text(open_page, server):
    if server.frontend != "react":
        pytest.skip("NiceGUI calls the API on the server; its error text is covered by tests/test_nicegui_client.py")
    page = open_page("Priya Raman")
    page.goto("/console")
    page.get_by_role("button", name="Free text", exact=True).click()
    box = page.get_by_role("textbox", name="Describe a change or ask a what-if …")
    box.fill("Cut the budget of PRJ-DEMO-1002 by 20 %")
    page.route("**/api/v1/steering/runs", lambda route: route.abort())
    page.get_by_role("button", name="Send", exact=True).click()
    expect(page.get_by_text("The server cannot be reached.")).to_be_visible()
    expect(box).to_have_value("Cut the budget of PRJ-DEMO-1002 by 20 %")


def test_a_long_wait_gets_a_hint_after_15_seconds(open_page, server):
    if server.frontend != "react":
        pytest.skip("a NiceGUI page is built on the server before it is sent")
    page = open_page("Priya Raman")
    page.route("**/api/v1/proposals?*", lambda route: None)  # never answered
    page.goto("/approvals")
    hint = page.get_by_text("This takes longer than usual.")
    expect(hint).to_be_hidden()
    expect(page.get_by_text("Loading …")).to_be_visible()
    seek = "(el, ms) => el.getAnimations().forEach((a) => { a.pause(); a.currentTime = ms; })"
    hint.evaluate(seek, 14_900)
    expect(hint).to_be_hidden()
    hint.evaluate(seek, 15_100)
    expect(hint).to_be_visible()
