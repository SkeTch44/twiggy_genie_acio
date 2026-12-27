"""Full-screen chat with a left drawer, Muse pattern.

No permanent sidebar and no top dropdown: a hamburger in the header
opens a drawer that slides in from the left over the chat, scrim
behind it. Chat history/new chat/orders/group/taste/Connection/
location live in that drawer; the header bar itself only carries the
hamburger on the left (no logo icon, no wordmark) and Cart with the
profile avatar beside it on the right. Profile shows
name, saved address, orders till now and Log out. Empty cart says so
in plain words.
"""
from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / 'genie-web'
        / 'index.html').read_text()


def _header():
    return HTML.split('id="topbar"')[1].split('id="drawerScrim"')[0]


def _drawer():
    return HTML.split('id="leftDrawer"')[1].split('id="thread"')[0]


def test_no_sidebar_no_dropdown_chat_is_full_screen():
    assert 'id="rail"' not in HTML
    assert 'id="chatsPanel"' not in HTML
    assert 'id="chatsBtn"' not in HTML
    assert 'id="topbar"' in HTML


def test_hamburger_opens_left_drawer():
    header = _header()
    assert 'id="menuBtn"' in header
    assert 'aria-controls="leftDrawer"' in header
    assert 'aria-expanded="false"' in header
    # Hamburger first on the left, Cart before profile avatar.
    assert header.index('id="menuBtn"') < header.index('id="cartBtn"')
    assert header.index('id="cartBtn"') < header.index('id="profileBtn"')
    # Drawer + scrim exist, drawer starts hidden off the left edge.
    assert 'id="drawerScrim"' in HTML
    assert 'id="leftDrawer"' in HTML
    assert 'id="drawerClose"' in _drawer()
    assert 'transform:translateX(-105%)' in HTML
    assert '#leftDrawer.open{transform:none' in HTML


def test_header_has_no_branding_but_elsewhere_keeps_it():
    header = _header()
    # Rohan: "Logo hta do upper se" — no logo icon, no wordmark on top.
    assert 'logo-mark' not in header
    assert 'logo-128.webp' not in header
    assert 'wordmark' not in header
    assert '#topbar .logo-mark' not in HTML  # orphaned CSS cleaned up
    assert '#topbar .wordmark' not in HTML
    # Branding remains in the drawer, Genie avatar, login and favicon.
    assert 'logo-mark' in _drawer()
    assert 'class="wordmark">Twiggy <em>Genie</em>' in _drawer()
    assert '<title>Twiggy Genie' in HTML
    assert '.msg.genie::before' in HTML and 'logo-128.webp' in HTML
    assert 'class="auth-logo"' in HTML
    assert 'rel="icon"' in HTML


def test_sidebar_items_live_in_left_drawer():
    drawer = _drawer()
    for needle in ['id="newOrderBtn"', 'id="chatList"', 'id="navOrders"',
                   'id="navCart"', 'id="navCartBadge"', 'id="navGroup"',
                   'id="navTaste"', 'id="connBtn"', 'Connection</button>',
                   'id="locBtn"', 'id="locStatus"', 'id="tasteLine"',
                   'id="tasteEdit"']:
        assert needle in drawer, needle


def test_connection_in_drawer_not_header():
    assert 'id="connBtn"' not in _header()
    assert 'Connection' not in _header()
    assert HTML.count('id="connBtn"') == 1
    assert 'id="connBtn"' in _drawer()


def test_drawer_transitions_and_close_paths():
    # One motion language: 300ms in / 220ms out, shared easing.
    assert 'transition:transform .3s var(--ease)' in HTML
    assert 'transition:transform .22s var(--ease)' in HTML
    assert '--ease:cubic-bezier(.2,0,0,1)' in HTML
    assert 'prefers-reduced-motion' in HTML
    # Close via scrim, close button and Esc; focus returns to hamburger.
    assert "$('#drawerScrim').onclick" in HTML
    assert "$('#drawerClose').onclick" in HTML
    assert "e.key==='Escape'" in HTML
    assert "$('#menuBtn').focus()" in HTML
    # Picking a chat / New chat closes the drawer (closePanels does).
    assert 'function closeLeftDrawer()' in HTML
    assert 'closeLeftDrawer();' in HTML.split('function closePanels()')[1]


def test_profile_panel_contents_and_logout_home():
    panel = HTML.split('id="profilePanel"')[1].split('id="drawerScrim"')[0]
    for needle in ['id="profileName"', 'Saved address',
                   'id="profileAddresses"', 'Orders till now',
                   'id="profileOrders"', 'id="logoutBtn"', 'Log out']:
        assert needle in panel, needle
    # Logout lives only in the profile panel now.
    assert HTML.count('id="logoutBtn"') == 1
    assert 'mLogout' not in HTML
    # Data comes from the existing endpoints, no new backend.
    assert "api('/api/addresses')" in HTML
    assert "api('/api/orders')" in HTML
    assert 'No saved address yet' in HTML
    assert 'No orders yet' in HTML


def test_empty_cart_plain_wording():
    assert 'There is nothing in the cart' in HTML


def test_panels_keyboard_and_aria():
    assert 'aria-expanded' in HTML and 'aria-controls="profilePanel"' in HTML
    assert 'aria-controls="leftDrawer"' in HTML
    assert "e.key==='Escape'" in HTML and 'closePanels()' in HTML
