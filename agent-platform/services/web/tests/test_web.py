"""Tests for the web tier.

There is no Python in this service, so these check the things that actually
break: nginx losing its upstream, the page reaching for something off-origin, a
service node disappearing from the topology, and the page turning a missing
value into a zero.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML_DIR = ROOT / "html"
CONF = (ROOT / "nginx" / "default.conf.template").read_text()
HTML = (HTML_DIR / "index.html").read_text()
CSS = (HTML_DIR / "styles.css").read_text()
JS = (HTML_DIR / "app.js").read_text()

SERVICES = ["client", "web", "api", "redis", "worker"]


# --- nginx ------------------------------------------------------------------


def test_config_has_a_health_endpoint():
    assert "location = /healthz" in CONF
    assert "return 200" in CONF


def test_config_proxies_api_with_a_template_variable():
    assert "proxy_pass http://${API_HOST}:${API_PORT}/;" in CONF
    assert "location /api/" in CONF


def test_config_never_exposes_metrics():
    assert "location = /api/metrics" in CONF
    assert "return 403" in CONF


def test_config_proxies_the_openapi_spec_for_the_docs_page():
    assert "location = /openapi.json" in CONF
    assert "proxy_pass http://${API_HOST}:${API_PORT}/openapi.json;" in CONF


def test_config_listens_on_the_unprivileged_port():
    assert re.search(r"listen\s+8080;", CONF)


# --- the page ---------------------------------------------------------------


def test_page_is_self_contained():
    assert 'href="/styles.css"' in HTML
    assert 'src="/app.js"' in HTML
    # No external origin of any kind: no CDN font, no icon set, no analytics.
    assert "http://" not in HTML
    assert "https://" not in HTML
    assert "//fonts." not in HTML
    assert "@import" not in CSS
    assert "url(http" not in CSS


def test_page_polls_only_the_status_endpoint():
    assert "fetch('/api/status'" in JS
    assert "/api/work" not in JS
    assert JS.count("fetch(") == 1


def test_page_refreshes_every_five_seconds():
    assert "POLL_MS = 5000" in JS
    assert "setInterval(poll, POLL_MS)" in JS


def test_every_service_has_a_node_in_both_layouts():
    for service in SERVICES:
        # Once in the wide diagram, once in the narrow one.
        assert HTML.count('data-node="%s"' % service) == 2, service


def test_the_topology_is_inline_svg_with_a_text_label_per_node():
    assert HTML.count("<svg") == 2
    assert "<img" not in HTML
    # Every node carries its state as a word, so colour is never the only signal.
    assert HTML.count('class="node-state"') == 2 * len(SERVICES)
    assert 'aria-label="Request path' in HTML


def test_values_start_unknown_never_zero():
    for slot in ("availability", "budget", "p95", "rate", "errors", "worker"):
        assert 'data-slot="%s">—<' % slot in HTML or 'data-slot="%s">unknown<' % slot in HTML, slot
    assert "setAllUnknown" in JS
    assert "'unknown'" in JS


def test_a_failed_poll_renders_instead_of_throwing():
    assert "renderUnreachable" in JS
    assert "AbortController" in JS
    assert "catch(" in JS
    # The pill goes to down when nothing answers.
    assert "data-state', 'down'" in JS or "setAttribute('data-state', 'down')" in JS


def test_the_aurora_is_decoration_only_and_cheap():
    # Inside the hero, behind the content, hidden from assistive tech.
    assert 'class="aurora" aria-hidden="true"' in HTML
    hero = HTML.split('class="hero"')[1].split("</section>")[0]
    assert 'class="aurora"' in hero
    assert hero.index('class="aurora"') < hero.index('class="hero-copy"')
    # Three gradients and one dot grid, and the grid stays under 10% opacity.
    assert CSS.count(".aurora .b") >= 3
    assert "aurora-dots" in CSS
    dots = CSS.split(".aurora .dots")[1].split("}")[0]
    opacity = float(re.search(r"opacity:\s*([0-9.]+)", dots).group(1))
    assert opacity <= 0.10, opacity
    # Motion is transform only: no filter, no blur() on a live layer, no
    # box-shadow animation. That is what keeps it on the compositor.
    assert "filter:" not in CSS
    assert "blur(" not in CSS
    for keyframe in CSS.split("@keyframes aurora")[1:]:
        block = keyframe.split("}\n}")[0]
        assert "transform:" in block
        assert "left:" not in block and "top:" not in block


def test_the_aurora_cannot_cover_the_content():
    hero = CSS.split(".hero {")[1].split("}")[0]
    assert "overflow: hidden" in hero
    assert ".hero > * { position: relative; z-index: 1; }" in CSS
    aurora = CSS.split(".aurora {")[1].split("}")[0]
    assert "z-index: 0" in aurora
    assert "pointer-events: none" in aurora


def test_a_sample_diagnosis_is_labelled_and_explained():
    # Mock output must never read as a live finding: the row is tagged and the
    # panel says, in words, that those rows are fixtures.
    assert 'class="panel-note"' in HTML
    assert "tag-sample" in JS
    assert "sample output" in JS
    assert "do not affect the status above" in JS


def test_the_page_never_inserts_html_from_the_api():
    assert "innerHTML" not in JS
    assert "insertAdjacentHTML" not in JS
    assert "document.write" not in JS


def test_semantics_and_live_regions():
    for landmark in ("<header", "<main", "<footer", "<h1", "<h2"):
        assert landmark in HTML, landmark
    assert 'aria-live="polite"' in HTML
    assert 'role="status"' in HTML


def test_focus_is_visible_and_motion_is_respected():
    assert ":focus-visible" in CSS
    assert "prefers-reduced-motion" in CSS
    # The reduced-motion block must actually kill both animation and transition.
    block = CSS.split("prefers-reduced-motion")[1]
    assert "animation: none" in block
    assert "transition: none" in block


def test_no_inline_secrets():
    for text in (HTML, JS):
        assert "apikey" not in text.lower()
        assert not re.search(r"(secret|token)\s*[:=]\s*['\"][A-Za-z0-9]{16,}", text)


def test_the_page_stays_small():
    total = sum(len(p.read_bytes()) for p in HTML_DIR.iterdir() if p.is_file())
    # Two hundred KB is the budget; this page is well under it.
    assert total < 200_000, total
