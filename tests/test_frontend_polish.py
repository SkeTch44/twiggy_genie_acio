from pathlib import Path

HTML = (Path(__file__).parents[1] / "genie-web/index.html").read_text()


def test_skeletons_and_empty_states():
    for needle in ["showSkeleton('cards')", "showSkeleton('chat')", "skeletonRows(3)",
                   "No orders yet", "No group yet", "There is nothing in the cart",
                   "Nothing matched that search", "@keyframes shimmer"]:
        assert needle in HTML


def test_optimistic_ui_with_rollback():
    for needle in ["userEl.classList.add('pending')", "userEl.classList.add('failed')",
                   "btn.textContent='Added ✓'", "state.plateItems=plateBefore",
                   "optimistic, re-render rolls back"]:
        assert needle in HTML


def test_responsive_and_no_layout_shift():
    for needle in ["@media(max-width:1100px)", "@media(max-width:760px)",
                   "@media(max-width:420px)", "scrollbar-gutter:stable",
                   "aspect-ratio:4/5", "height:clamp(320px,38vw,380px)",
                   "env(safe-area-inset-bottom)", "prefers-reduced-motion"]:
        assert needle in HTML
