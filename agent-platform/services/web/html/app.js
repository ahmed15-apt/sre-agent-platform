/* The whole client: poll /api/status every 5 seconds and write the answer into
   the page. No framework, no build step, no dependency. About 150 lines,
   because a status page that needs a bundler is a status page nobody debugs.

   Rules this file keeps:
   - A missing value is "unknown", never 0. The api already sends null for
     anything it could not measure; this file must not turn that into a number.
   - The api being unreachable is a state the page renders, not an error it
     throws. The pill goes to "down" and every value becomes "unknown".
   - Nothing is inserted as HTML. Everything goes through textContent, so a
     diagnosis summary containing markup is text on the page, not markup. */

(function () {
  'use strict';

  var POLL_MS = 5000;
  var REQUEST_TIMEOUT_MS = 4000;
  var MAX_RUNS = 3;

  var els = {
    pill: document.getElementById('pill'),
    pillText: document.getElementById('pill-text'),
    notice: document.getElementById('notice'),
    availability: document.getElementById('slo-availability'),
    target: document.getElementById('slo-target'),
    availabilityMeter: document.getElementById('slo-meter'),
    budget: document.getElementById('slo-budget'),
    budgetMeter: document.getElementById('budget-meter'),
    p95: document.getElementById('slo-p95'),
    p95Target: document.getElementById('slo-p95-target'),
    p95Meter: document.getElementById('p95-meter'),
    rate: document.getElementById('traffic-rate'),
    errors: document.getElementById('traffic-errors'),
    worker: document.getElementById('traffic-worker'),
    runs: document.getElementById('runs'),
    runsNote: document.getElementById('runs-note'),
    runsCount: document.getElementById('runs-count'),
    sources: document.getElementById('sources'),
    updated: document.getElementById('updated')
  };

  var lastGoodAt = null;
  var lastValues = {};
  var polling = false;

  function pct(value) {
    return (value * 100).toFixed(value >= 0.999 ? 2 : 1) + '%';
  }

  function clock(date) {
    return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }

  function ago(iso) {
    var then = new Date(iso).getTime();
    if (isNaN(then)) return 'unknown';
    var seconds = Math.max(0, Math.round((Date.now() - then) / 1000));
    if (seconds < 60) return seconds + 's ago';
    if (seconds < 3600) return Math.round(seconds / 60) + 'm ago';
    if (seconds < 86400) return Math.round(seconds / 3600) + 'h ago';
    return Math.round(seconds / 86400) + 'd ago';
  }

  /* Write a value, and fade it only when it actually changed. Comparing against
     the last write is what keeps a 5-second refresh from flashing the page. */
  function setValue(el, text, key) {
    if (!el) return;
    var changed = lastValues[key] !== text;
    el.textContent = text;
    if (changed && key) {
      lastValues[key] = text;
      el.classList.remove('flash');
      // Reflow so the animation restarts even on two changes in a row.
      void el.offsetWidth;
      el.classList.add('flash');
    }
  }

  function setNode(name, state) {
    var nodes = document.querySelectorAll('[data-node="' + name + '"]');
    for (var i = 0; i < nodes.length; i++) {
      nodes[i].setAttribute('data-state', state);
      var label = nodes[i].querySelector('.node-state');
      if (label) label.textContent = state;
    }
  }

  function setRateLabels(rate) {
    var text = rate === null || rate === undefined ? '—' : rate.toFixed(1) + '/s';
    var labels = document.querySelectorAll('[data-edge-rate]');
    for (var i = 0; i < labels.length; i++) labels[i].textContent = text;
  }

  function setTone(el, tone) {
    if (el) el.setAttribute('data-tone', tone);
  }

  function setMeter(el, width, colour) {
    if (!el) return;
    el.style.width = Math.max(0, Math.min(100, width)) + '%';
    if (colour) el.style.background = colour;
  }

  function renderRuns(diagnoses) {
    els.runs.textContent = '';
    if (!diagnoses.length) {
      var empty = document.createElement('li');
      empty.className = 'run empty';
      empty.appendChild(document.createTextNode('No diagnosis yet. '));
      var code = document.createElement('code');
      code.textContent = 'POST /api/diagnose';
      empty.appendChild(code);
      empty.appendChild(document.createTextNode(' and it appears here.'));
      els.runs.appendChild(empty);
      els.runsCount.textContent = '0';
      return;
    }
    diagnoses.slice(0, MAX_RUNS).forEach(function (item) {
      var li = document.createElement('li');
      li.className = 'run';

      var tags = document.createElement('span');
      tags.className = 'run-tags';

      var sev = document.createElement('span');
      sev.className = 'sev';
      sev.setAttribute('data-severity', item.severity);
      sev.textContent = item.severity;
      tags.appendChild(sev);

      // A diagnosis from the mock provider is fixture output. It is labelled,
      // and the api keeps it out of the status rule: a sample must never read
      // as a live finding.
      if (item.sample) {
        var sample = document.createElement('span');
        sample.className = 'tag-sample';
        sample.textContent = 'sample';
        sample.title = 'Example output from the mock provider, not a live finding';
        tags.appendChild(sample);
      }

      var summary = document.createElement('span');
      summary.className = 'run-summary';
      summary.textContent = item.summary;

      var time = document.createElement('span');
      time.className = 'run-time';
      time.textContent = ago(item.at);

      li.appendChild(tags);
      li.appendChild(summary);
      li.appendChild(time);
      els.runs.appendChild(li);
    });
    var samples = diagnoses.filter(function (item) { return item.sample; }).length;
    if (els.runsNote) {
      els.runsNote.textContent = samples
        ? 'Example output from the mock provider: these rows are fixtures, so they are labelled and they do not affect the status above. Set LLM_PROVIDER to gemini or nvidia for real findings.'
        : '';
    }
    if (samples === diagnoses.length) {
      els.runsCount.textContent = 'sample output · mock provider';
    } else if (samples > 0) {
      els.runsCount.textContent = diagnoses.length + ' recent · ' + samples + ' sample';
    } else {
      els.runsCount.textContent = diagnoses.length + ' recent';
    }
  }

  function setAllUnknown() {
    setNode('web', 'unknown');
    setNode('api', 'unknown');
    setNode('redis', 'unknown');
    setNode('worker', 'unknown');
    setRateLabels(null);
    setValue(els.availability, 'unknown', 'availability');
    setValue(els.budget, 'unknown', 'budget');
    setValue(els.p95, 'unknown', 'p95');
    setTone(els.availability, 'unknown');
    setTone(els.budget, 'unknown');
    setTone(els.p95, 'unknown');
    setValue(els.rate, 'unknown', 'rate');
    setValue(els.errors, 'unknown', 'errors');
    setValue(els.worker, 'unknown', 'worker');
    setMeter(els.availabilityMeter, 0, 'var(--unknown)');
    setMeter(els.budgetMeter, 0, 'var(--unknown)');
    setMeter(els.p95Meter, 0, 'var(--unknown)');
    els.runs.textContent = '';
    var unknownRow = document.createElement('li');
    unknownRow.className = 'run empty';
    unknownRow.textContent = 'Diagnosis history is unavailable while the api is unreachable.';
    els.runs.appendChild(unknownRow);
    els.runsCount.textContent = '—';
    if (els.runsNote) els.runsNote.textContent = '';
  }

  function render(payload) {
    var status = payload.status || 'unknown';
    els.pill.setAttribute('data-state', status);
    els.pillText.textContent = status;

    payload.services.forEach(function (service) {
      setNode(service.name, service.state);
      if (service.name === 'worker') {
        setValue(els.worker, service.detail, 'worker');
      }
    });
    // The browser got this page, so the client node is up by definition.
    setNode('client', 'up');

    var traffic = payload.traffic || {};
    var slo = payload.slo || {};

    setRateLabels(traffic.request_rate_per_second);
    setValue(
      els.rate,
      traffic.request_rate_per_second === null || traffic.request_rate_per_second === undefined
        ? 'unknown'
        : traffic.request_rate_per_second.toFixed(2) + '/s',
      'rate'
    );
    setValue(
      els.errors,
      traffic.error_rate === null || traffic.error_rate === undefined
        ? 'unknown'
        : pct(traffic.error_rate),
      'errors'
    );

    els.target.textContent = pct(slo.target || 0.995);
    els.p95Target.textContent = String(slo.p95_target_ms || 300);

    if (slo.availability === null || slo.availability === undefined) {
      setValue(els.availability, 'unknown', 'availability');
      setMeter(els.availabilityMeter, 0, 'var(--unknown)');
    } else {
      setValue(els.availability, pct(slo.availability), 'availability');
      var target = slo.target || 0.995;
      var availabilityTone = slo.availability >= target ? 'ok' : slo.availability >= target - 0.005 ? 'warn' : 'bad';
      setTone(els.availability, availabilityTone);
      setMeter(
        els.availabilityMeter,
        slo.availability * 100,
        availabilityTone === 'ok' ? 'var(--ok)' : availabilityTone === 'warn' ? 'var(--warn)' : 'var(--bad)'
      );
    }

    if (slo.error_budget_remaining === null || slo.error_budget_remaining === undefined) {
      setValue(els.budget, 'unknown', 'budget');
      setMeter(els.budgetMeter, 0, 'var(--unknown)');
    } else {
      setValue(els.budget, Math.round(slo.error_budget_remaining * 100) + '%', 'budget');
      var budgetTone = slo.error_budget_remaining < 0.05 ? 'bad' : slo.error_budget_remaining < 0.25 ? 'warn' : 'ok';
      setTone(els.budget, budgetTone);
      setMeter(els.budgetMeter, slo.error_budget_remaining * 100, 'var(--' + (budgetTone === 'ok' ? 'ok' : budgetTone) + ')');
    }

    if (slo.p95_latency_ms === null || slo.p95_latency_ms === undefined) {
      setValue(els.p95, 'unknown', 'p95');
      setMeter(els.p95Meter, 0, 'var(--unknown)');
    } else {
      setValue(els.p95, Math.round(slo.p95_latency_ms) + ' ms', 'p95');
      var objective = slo.p95_target_ms || 300;
      var p95Tone = slo.p95_latency_ms <= objective ? 'ok' : slo.p95_latency_ms <= objective * 1.5 ? 'warn' : 'bad';
      setTone(els.p95, p95Tone);
      setMeter(els.p95Meter, (slo.p95_latency_ms / objective) * 100, 'var(--' + (p95Tone === 'ok' ? 'ok' : p95Tone) + ')');
    }

    renderRuns(payload.diagnoses || []);

    var sources = payload.sources || {};
    var parts = Object.keys(sources).map(function (key) {
      return key + ' ' + sources[key];
    });
    setValue(els.sources, parts.length ? parts.join(' · ') : 'none', 'sources');

    lastGoodAt = new Date();
    setValue(els.updated, clock(lastGoodAt), 'updated');
    els.notice.setAttribute('data-visible', 'false');
    els.notice.textContent = '';
  }

  function renderUnreachable(reason) {
    els.pill.setAttribute('data-state', 'down');
    els.pillText.textContent = 'down';
    setAllUnknown();
    // The reason goes to the console, not to the reader: "HTTP Error 502" is a
    // detail for whoever is debugging, not for someone checking the platform.
    if (window.console && console.warn) console.warn('status poll failed:', reason);
    var since = lastGoodAt ? ' Last good poll at ' + clock(lastGoodAt) + '.' : '';
    els.notice.textContent = 'The api is not answering, so every value below is unknown.' + since;
    els.notice.setAttribute('data-visible', 'true');
    setValue(els.sources, 'no source answered', 'sources');
  }

  function poll() {
    if (polling) return;
    polling = true;

    var controller = new AbortController();
    var timer = setTimeout(function () { controller.abort(); }, REQUEST_TIMEOUT_MS);

    fetch('/api/status', {
      headers: { accept: 'application/json' },
      cache: 'no-store',
      signal: controller.signal
    })
      .then(function (response) {
        if (!response.ok) throw new Error('HTTP ' + response.status);
        return response.json();
      })
      .then(render)
      .catch(function (error) {
        // A timeout, a refused connection and a 502 from nginx are the same
        // thing to this page: the api did not answer.
        renderUnreachable(error && error.name === 'AbortError' ? 'timeout' : String(error.message || error));
      })
      .then(function () {
        clearTimeout(timer);
        polling = false;
      });
  }

  poll();
  setInterval(poll, POLL_MS);
  // A tab that was asleep should catch up the moment it comes back.
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) poll();
  });
})();
