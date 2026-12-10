// Live game screen for the host (projector), the facilitator (the host's
// private screen) and players (phones).
// The server sends a full snapshot after every change (games/state.py); this
// file only turns snapshots into DOM and sends the few actions back.

(() => {
  const root = document.getElementById("game");
  const role = root.dataset.role;
  const shortcode = root.dataset.shortcode;
  const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)").matches;

  const SHAPES = ["triangle", "diamond", "circle", "square"];
  const SHAPE_SVG = {
    triangle: '<polygon points="12,3 22,21 2,21"/>',
    diamond: '<polygon points="12,2 22,12 12,22 2,12"/>',
    circle: '<circle cx="12" cy="12" r="10"/>',
    square: '<rect x="3" y="3" width="18" height="18"/>',
  };

  let socket = null;
  let retryMs = 500;
  let timer = null;
  let closeSent = false;
  let lastPhaseKey = "";

  // --- tiny DOM helper ------------------------------------------------

  function h(tag, attrs = {}, ...children) {
    const el = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value === false || value == null) continue;
      if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
      else if (key === "style") Object.assign(el.style, value);
      else el.setAttribute(key, value === true ? "" : value);
    }
    el.append(...children.flat().filter((c) => c != null && c !== false));
    return el;
  }

  function shape(index) {
    const name = SHAPES[index % SHAPES.length];
    const span = h("span", { class: "shape", "aria-hidden": "true" });
    span.innerHTML = `<svg viewBox="0 0 24 24">${SHAPE_SVG[name]}</svg>`;
    return span;
  }

  // --- socket --------------------------------------------------------------

  function connect() {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const view = role === "facilitator" ? "?view=facilitator" : "";
    socket = new WebSocket(`${scheme}://${location.host}/ws/games/${shortcode}/${view}`);
    socket.onopen = () => { retryMs = 500; };
    socket.onmessage = (e) => render(JSON.parse(e.data));
    socket.onclose = (e) => {
      if (e.code === 4003 || e.code === 4004) {
        show(h("div", { class: "stage-card" },
          h("h1", {}, e.code === 4004 ? "That game has ended" : "You're not in this game"),
          h("p", {}, h("a", { class: "button primary", href: "/play/" }, "Join a game"))));
        return;
      }
      status("Reconnecting…");
      setTimeout(connect, retryMs);
      retryMs = Math.min(retryMs * 2, 8000);
    };
  }

  function send(action, extra = {}) {
    if (socket?.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({ action, ...extra }));
    }
  }

  function status(text) {
    let el = document.querySelector(".stage-status");
    if (!el) {
      el = h("p", { class: "stage-status", role: "status" });
      document.body.append(el);
    }
    el.textContent = text;
    el.hidden = !text;
  }

  function show(...nodes) {
    clearInterval(timer);
    root.replaceChildren(...nodes.flat().filter((n) => n != null && n !== false));
  }

  // --- render ----------------------------------------------------------------

  function render(state) {
    status("");
    const key = `${state.phase}:${state.kwestion?.position ?? ""}:${state.peer?.round ?? ""}`;
    if (key !== lastPhaseKey) closeSent = false;
    lastPhaseKey = key;

    if (state.mode === "challenge") {
      challenge(state);
      return;
    }
    if (role === "facilitator") {
      facilitator(state);
      return;
    }
    const view = {
      host: { lobby: hostLobby, kwestion: hostKwestion, reveal: hostReveal, discuss: hostDiscuss, finished: finished },
      player: { lobby: playerLobby, kwestion: playerKwestion, reveal: playerReveal, discuss: playerDiscuss, finished: finished },
    }[role][state.phase];
    view(state);
  }

  // Host --------------------------------------------------------------------

  function hostLobby(state) {
    const digits = [...state.shortcode].map((d) => h("span", { class: "digit" }, d));
    show(
      h("header", { class: "stage-head" },
        h("p", { class: "stage-title" }, state.kwiz_title,
          state.peer_instruction ? h("span", { class: "stage-badge" }, "Peer instruction") : null),
        h("span", { class: "stage-tools" },
          facilitateLink(),
          h("button", { class: "button quiet small", onclick: () => confirmEnd() }, "End game"))),
      h("section", { class: "lobby" },
        h("div", { class: "lobby-join" },
          h("div", { class: "lobby-code" },
            h("p", { class: "lobby-how" }, "Go to ",
              h("a", { href: root.dataset.joinUrl, target: "_blank" }, bare(root.dataset.joinUrl)), " and enter"),
            h("p", { class: "shortcode", "aria-label": `Game code ${state.shortcode}` }, digits)),
          joinQr()),
        shareLink(root.dataset.shareUrl),
        h("p", { class: "lobby-count" },
          state.player_count === 0
            ? "Waiting for players to join"
            : `${state.player_count} player${state.player_count === 1 ? "" : "s"} in`),
        h("ul", { class: "lobby-players" },
          state.players.map((p) => h("li", {}, p.nickname))),
        h("button", {
          class: "button primary big",
          disabled: state.player_count === 0,
          onclick: () => send("start"),
          "data-testid": "start-game",
        }, "Start the kwiz")),
    );
  }

  // The invite link as a QR code (drawn by the server into a <template>),
  // so people in the room can join by pointing a phone camera at it.
  function joinQr() {
    const template = document.getElementById("join-qr");
    return template ? template.content.firstElementChild.cloneNode(true) : null;
  }

  // "https://host/play/" -> "host/play", for reading off a projector.
  function bare(url) {
    return url.replace(/^https?:\/\//, "").replace(/\/$/, "");
  }

  // The invite link, with the code already filled in, for pasting into chat
  // or a course page. Copy works on any https page; Share only where the
  // browser has a share sheet (phones, mostly).
  function shareLink(url) {
    const flash = (button, text) => {
      const label = button.textContent;
      button.textContent = text;
      setTimeout(() => { button.textContent = label; }, 2000);
    };
    const copy = h("button", {
      type: "button",
      class: "button small",
      onclick: async (event) => {
        const button = event.currentTarget;
        try {
          await navigator.clipboard.writeText(url);
          flash(button, "Copied!");
        } catch {
          getSelection().selectAllChildren(link);
          flash(button, "Press Ctrl+C");
        }
      },
    }, "Copy link");
    const share = navigator.share && h("button", {
      type: "button",
      class: "button small",
      onclick: () => navigator.share({ title: "Join my KahDuke game", url }).catch(() => {}),
    }, "Share…");
    const link = h("a", { href: url, target: "_blank" }, bare(url));
    return h("p", { class: "lobby-share" }, "Invite link: ", link, copy, share);
  }

  // Opens the private facilitator screen in its own window, for a laptop
  // screen that isn't mirrored. It only works in a browser that can host
  // this game, so showing the link on the projector gives nothing away.
  function facilitateLink() {
    const url = root.dataset.facilitateUrl;
    return url ? h("a", { class: "button quiet small", href: url, target: "kahduke-facilitator" }, "Facilitator view") : null;
  }

  // "Vote 1" or "Revote" for a peer-instruction kwestion; nothing otherwise.
  function roundLabel(state) {
    if (!state.peer) return null;
    return h("span", { class: "stage-badge" }, state.peer.round === 1 ? "Vote 1" : "Revote");
  }

  function kwestionHeader(state) {
    const k = state.kwestion;
    return h("header", { class: "stage-head" },
      h("p", { class: "stage-title" }, `Kwestion ${k.number} of ${k.total}`, roundLabel(state)),
      h("span", { class: "stage-tools" },
        facilitateLink(),
        h("p", { class: "stage-code" }, `Code ${state.shortcode}`)));
  }

  function prompt(k) {
    return [
      h("h1", { class: "prompt" }, k.prompt),
      k.media_url ? h("img", { class: "prompt-media", src: k.media_url, alt: "" }) : null,
    ];
  }

  function countdown(k, onZero) {
    const deadline = performance.now() + (k.remaining_ms ?? 0);
    const fraction = (k.remaining_ms ?? 0) / (k.time_limit_sec * 1000);
    const number = h("span", { class: "countdown-number" });
    const bar = h("span", { class: "countdown-bar", style: { transform: `scaleX(${fraction})` } });
    const wrap = h("div", { class: "countdown", role: "timer" }, h("span", { class: "countdown-track" }, bar), number);

    const tick = () => {
      const left = Math.max(deadline - performance.now(), 0);
      number.textContent = Math.ceil(left / 1000);
      if (reducedMotion) bar.style.transform = `scaleX(${left / (k.time_limit_sec * 1000)})`;
      if (left <= 0) {
        clearInterval(timer);
        onZero?.();
      }
    };
    requestAnimationFrame(() => {
      if (!reducedMotion) {
        // Commit the starting width before animating, or it jumps to zero.
        void bar.offsetWidth;
        bar.style.transition = `transform ${k.remaining_ms}ms linear`;
        bar.style.transform = "scaleX(0)";
      }
    });
    return { wrap, start: () => { tick(); timer = setInterval(tick, 200); } };
  }

  function hostKwestion(state) {
    const k = state.kwestion;
    const clock = countdown(k, () => {
      if (!closeSent) { closeSent = true; send("close"); }
    });
    show(
      kwestionHeader(state),
      clock.wrap,
      h("section", { class: "kwestion-stage" },
        ...prompt(k),
        h("p", { class: "answered" }, `${state.answered} of ${state.player_count} answered`),
        h("ol", { class: "tiles" },
          k.choices.map((c, i) => h("li", { class: `tile tile-${i % 4}` }, shape(i), h("span", {}, c.body))))),
      h("footer", { class: "stage-foot" },
        h("button", {
          class: "button quiet",
          onclick: () => send("close"),
          "data-testid": "close-kwestion",
        }, "Show results now")),
    );
    clock.start();
  }

  // What the tiles show after a kwestion closes depends on its reveal mode
  // (games/state.py sends only what the mode allows):
  //   full   - right answers keep full color, wrong ones fade, with counts
  //   counts - every tile looks the same, with counts
  //   hidden - the plain tiles, nothing else
  function revealTiles(k, state, extraClass = "") {
    const mode = state.reveal_mode;
    if (mode === "hidden") {
      return h("ol", { class: `tiles ${extraClass}` },
        k.choices.map((c, i) => h("li", { class: `tile tile-${i % 4}` }, shape(i), h("span", {}, c.body))));
    }
    const byId = Object.fromEntries(state.reveal.map((r) => [r.id, r]));
    const most = Math.max(1, ...state.reveal.map((r) => r.count));
    return h("ol", { class: `tiles revealed ${extraClass}` },
      k.choices.map((c, i) => {
        const r = byId[c.id];
        const credit = r.correctness;
        const verdict = mode === "full" ? (credit > 0 ? " is-correct" : " is-wrong") : "";
        return h("li", {
          class: `tile tile-${i % 4}${verdict}`,
          style: { "--count": r.count / most },
        },
        shape(i),
        h("span", {}, c.body),
        credit > 0 && credit < 1 ? h("span", { class: "tile-credit" }, `${Math.round(credit * 100)}% credit`) : null,
        credit === 1 ? h("span", { class: "tile-credit" }, "Correct") : null,
        h("span", { class: "tile-count" },
          r.before != null ? h("span", { class: "tile-before" }, `${r.before} → `) : null,
          String(r.count)));
      }));
  }

  function leaderboard(rows, me) {
    return h("ol", { class: "leaderboard" },
      rows.map((p) => h("li", { class: me && p.id === me.id ? "me" : null },
        h("span", { class: "lb-name" }, p.nickname),
        h("span", { class: "lb-score" }, p.score.toLocaleString()))));
  }

  function plainTiles(k) {
    return h("ol", { class: "tiles" },
      k.choices.map((c, i) => h("li", { class: `tile tile-${i % 4}` }, shape(i), h("span", {}, c.body))));
  }

  // Peer instruction controls, shared by the projector and the facilitator:
  // after the first vote, discuss and/or revote, or skip the revote.
  function peerControls(state, big = true) {
    const size = big ? " big" : "";
    return [
      state.phase === "reveal" ? h("button", {
        class: `button primary${size}`, onclick: () => send("discuss"), "data-testid": "discuss",
      }, "Discuss with neighbors") : null,
      h("button", {
        class: `button${state.phase === "discuss" ? " primary" : ""}${size}`, onclick: () => send("revote"), "data-testid": "revote",
      }, state.phase === "discuss" ? "Revote" : "Revote now"),
      h("button", {
        class: "button quiet", onclick: () => send("next"), "data-testid": "skip-revote",
      }, "Skip the revote"),
    ];
  }

  function hostReveal(state) {
    const k = state.kwestion;
    if (state.peer?.round === 1) {
      // The first vote shows no results: the class discusses unanchored.
      show(
        kwestionHeader(state),
        h("section", { class: "kwestion-stage" },
          ...prompt(k),
          h("p", { class: "answered" }, `Votes are in: ${state.answered} of ${state.player_count}`),
          plainTiles(k)),
        h("footer", { class: "stage-foot" }, peerControls(state)),
      );
      return;
    }
    const last = k.number === k.total;
    show(
      kwestionHeader(state),
      h("section", { class: "kwestion-stage" },
        ...prompt(k),
        state.reveal_mode === "full" ? null
          : h("p", { class: "answered" }, `${state.answered} of ${state.player_count} answered`),
        revealTiles(k, state)),
      state.leaderboard ? h("section", { class: "standings" },
        h("h2", {}, "Top scores"),
        leaderboard(state.leaderboard)) : null,
      h("footer", { class: "stage-foot" },
        h("button", {
          class: "button primary big",
          onclick: () => send("next"),
          "data-testid": "next-kwestion",
          "data-last": last,
        }, last ? "Show final results" : "Next kwestion")),
    );
  }

  function hostDiscuss(state) {
    const k = state.kwestion;
    show(
      kwestionHeader(state),
      h("section", { class: "kwestion-stage" },
        h("p", { class: "discuss-call" }, "Turn to a neighbor. Explain your answer, and try to convince them."),
        ...prompt(k),
        plainTiles(k)),
      h("footer", { class: "stage-foot" }, peerControls(state)),
    );
  }

  function confirmEnd() {
    if (confirm("End this game for everyone?")) send("end");
  }

  // Player ------------------------------------------------------------------

  // A choice's text, or nothing when the kwiz shows only shapes on phones.
  function body(choice) {
    return choice?.body ? h("span", {}, choice.body) : null;
  }

  function playerLobby(state) {
    show(h("section", { class: "stage-card", "data-testid": "player-lobby" },
      h("h1", {}, `You're in, ${state.me.nickname}`),
      h("p", {}, "Watch the host's screen. The first kwestion appears here when they start."),
      h("p", { class: "lobby-count" }, `${state.player_count} player${state.player_count === 1 ? "" : "s"} in`)));
  }

  function playerKwestion(state) {
    const k = state.kwestion;
    if (state.me.answered_choice_id != null) {
      const i = k.choices.findIndex((c) => c.id === state.me.answered_choice_id);
      show(h("section", { class: "stage-card", "data-testid": "answer-locked" },
        h("p", { class: `locked tile tile-${i % 4}` }, shape(i), body(k.choices[i])),
        h("h1", {}, "Answer locked in"),
        h("p", {}, `${state.answered} of ${state.player_count} answered`)));
      return;
    }
    const clock = countdown(k);
    // The kwiz may keep the kwestion (and even the answers) off phones, so
    // the room reads them on the projector.
    const shapesOnly = k.choices.every((c) => !c.body);
    show(
      clock.wrap,
      state.peer?.round === 2 ? h("p", { class: "player-round" },
        state.peer.same_kwestion ? "Revote: same kwestion, new answer?" : "Revote: a related kwestion") : null,
      h("p", { class: "player-prompt" }, k.prompt || "Read the kwestion on the main screen"),
      h("div", { class: `tiles player-tiles${shapesOnly ? " shapes-only" : ""}` },
        k.choices.map((c, i) => h("button", {
          class: `tile tile-${i % 4}`,
          "data-testid": "answer-choice",
          onclick: (e) => {
            root.querySelectorAll(".player-tiles button").forEach((b) => { b.disabled = true; });
            e.currentTarget.classList.add("chosen");
            send("answer", { choice_id: c.id });
          },
          "aria-label": c.body ? null : `Answer ${i + 1}, the ${SHAPES[i % SHAPES.length]}`,
        }, shape(i), body(c)))),
    );
    clock.start();
  }

  function playerReveal(state) {
    const me = state.me;
    if (state.reveal_mode !== "full") {
      // Don't say whether the answer was right: just that it counted.
      const k = state.kwestion;
      const i = k.choices.findIndex((c) => c.id === me.answered_choice_id);
      show(h("section", { class: "stage-card", "data-testid": "player-result" },
        i >= 0 ? h("p", { class: `locked tile tile-${i % 4}` }, shape(i), body(k.choices[i])) : null,
        h("h1", {}, i >= 0 ? "Answer recorded" : "Time's up"),
        state.peer?.round === 1 ? h("p", {}, "You'll talk it over, then vote again.") : null,
        state.reveal_mode === "counts" ? revealTiles(k, state, "player-counts") : null,
        standing(state)));
      return;
    }
    const answered = me.answered_choice_id != null;
    const points = me.points_awarded ?? 0;
    let headline;
    if (!answered) headline = "Time's up";
    else if (points > 0) headline = `+${points.toLocaleString()} points`;
    else headline = "Not this time";
    show(h("section", {
      class: `stage-card result ${points > 0 ? "gained" : "missed"}`,
      "data-testid": "player-result",
    },
      h("h1", {}, headline),
      standing(state)));
  }

  function playerDiscuss(state) {
    const k = state.kwestion;
    const i = k.choices.findIndex((c) => c.id === state.me.answered_choice_id);
    show(h("section", { class: "stage-card", "data-testid": "player-discuss" },
      h("h1", {}, "Talk it over"),
      i >= 0
        ? [h("p", {}, "You picked"), h("p", { class: `locked tile tile-${i % 4}` }, shape(i), body(k.choices[i]))]
        : h("p", {}, "You didn't vote this time, but join in."),
      h("p", {}, "Explain your thinking to a neighbor, and hear theirs. You'll vote again in a moment.")));
  }

  function standing(state) {
    if (!state.scored) return null;
    return h("p", {}, `${state.me.score.toLocaleString()} points, place ${state.me.rank} of ${state.player_count}`);
  }

  // Both --------------------------------------------------------------------

  function finished(state) {
    const done = h("p", {}, h("a", { class: "button primary", href: root.dataset.doneUrl },
      role === "host" ? "Back to my kwizzes" : "Done"));
    if (!state.scored) {
      // Nothing was revealed, so there are no scores to rank.
      show(
        h("header", { class: "stage-head" }, h("p", { class: "stage-title" }, state.kwiz_title)),
        h("section", { class: "final", "data-testid": "final-results" }, h("h1", {}, "That's the end"),
          h("p", {}, "Thanks for playing."), done));
      return;
    }
    const [first, second, third] = state.leaderboard;
    const step = (p, place) => p ? h("li", { class: `podium-${place}` },
      h("span", { class: "podium-name" }, p.nickname),
      h("span", { class: "podium-score" }, p.score.toLocaleString()),
      h("span", { class: "podium-block" }, String(place))) : null;
    show(
      h("header", { class: "stage-head" },
        h("p", { class: "stage-title" }, state.kwiz_title)),
      h("section", { class: "final", "data-testid": "final-results" },
        h("h1", {}, "Final results"),
        h("ol", { class: "podium" }, step(second, 2), step(first, 1), step(third, 3)),
        state.me ? h("p", { class: "final-me" },
          `You finished in place ${state.me.rank} with ${state.me.score.toLocaleString()} points.`) : null,
        done),
    );
  }

  // Facilitator ---------------------------------------------------------------
  // The host's private screen (games/state.py adds `facilitator` to its
  // snapshots): live counts and the right answers even while voting is open
  // or the reveal mode hides them, the first vote next to the revote, and the
  // controls. The projector follows along.

  const REVEAL_NOTE = {
    full: "The projector shows the answer and the counts.",
    counts: "The projector shows the counts, not the answer.",
    hidden: "The projector shows no results.",
  };

  function facilitator(state) {
    const head = h("header", { class: "stage-head" },
      h("p", { class: "stage-title" }, `Facilitating ${state.kwiz_title}`,
        state.peer_instruction ? h("span", { class: "stage-badge" }, "Peer instruction") : null),
      h("span", { class: "stage-tools" },
        h("a", { class: "button quiet small", href: root.dataset.hostUrl, target: "kahduke-host" }, "Projector screen"),
        state.phase === "finished" ? null
          : h("button", { class: "button quiet small", onclick: () => confirmEnd() }, "End game")));

    if (state.phase === "lobby") {
      show(head, h("section", { class: "facilitator" },
        h("p", { class: "fac-status" }, `Code ${state.shortcode} · ${state.player_count} player${state.player_count === 1 ? "" : "s"} in`),
        h("ul", { class: "lobby-players" }, state.players.map((p) => h("li", {}, p.nickname))),
        h("p", { class: "fac-controls" }, h("button", {
          class: "button primary", disabled: state.player_count === 0, onclick: () => send("start"),
        }, "Start the kwiz"))));
      return;
    }
    if (state.phase === "finished") {
      show(head, h("section", { class: "facilitator" },
        h("h1", {}, "That's the end"),
        state.leaderboard ? leaderboard(state.leaderboard) : null,
        h("p", {}, h("a", { class: "button primary", href: root.dataset.doneUrl }, "Back to my kwizzes"))));
      return;
    }

    const k = state.kwestion;
    const f = state.facilitator;
    const peer = state.peer;
    const open = state.phase === "kwestion";
    let where;
    if (state.phase === "discuss") where = "Discussing";
    else if (peer) where = `${peer.round === 1 ? "Vote 1" : "Revote"} ${open ? "open" : "closed"}`;
    else where = open ? "Voting open" : "Voting closed";

    let clock = null;
    if (open) {
      clock = countdown(k, () => {
        // Close it here too, in case the projector screen isn't open.
        if (!closeSent) { closeSent = true; send("close"); }
      });
    }

    let controls;
    if (open) {
      controls = [h("button", { class: "button primary", onclick: () => send("close"), "data-testid": "close-kwestion" }, "Close voting")];
    } else if (peer?.round === 1) {
      controls = peerControls(state, false);
    } else {
      const last = k.number === k.total;
      controls = [h("button", { class: "button primary", onclick: () => send("next"), "data-testid": "next-kwestion" },
        last ? "Show final results" : "Next kwestion")];
    }

    // Same kwestion again: each choice gets a bar per vote. A related
    // kwestion: the first vote gets its own list.
    const sameAgain = peer?.round === 2 && peer.same_kwestion && f.first;
    const firstById = sameAgain ? Object.fromEntries(f.first.choices.map((c) => [c.id, c.count])) : {};
    const most = Math.max(1, ...f.now.choices.map((c) => c.count), ...Object.values(firstById));

    const tallyList = (choices, withBefore) => h("ol", { class: "fac-tally" }, choices.map((c, i) => h("li", {
      class: c.correctness >= 1 ? "right" : c.correctness > 0 ? "partly" : null,
    },
    shape(i),
    h("span", { class: "fac-body" }, c.correctness >= 1 ? "✓ " : c.correctness > 0 ? `${Math.round(c.correctness * 100)}% ` : "", c.body),
    h("span", { class: "fac-bars" },
      withBefore ? bar(firstById[c.id] ?? 0, most, "Vote 1") : null,
      bar(c.count, most, withBefore ? "Revote" : null)))));

    const pct = (t) => t.credit_pct == null ? "–" : `${t.credit_pct}%`;
    let summary = `${state.answered} of ${state.player_count} answered · ${pct(f.now)} right`;
    if (f.first) summary = `Right: ${pct(f.first)} on vote 1 → ${pct(f.now)} on the revote`;

    show(head,
      clock ? clock.wrap : null,
      h("section", { class: "facilitator" },
        h("p", { class: "fac-status" }, `Kwestion ${k.number} of ${k.total} · ${where} · code ${state.shortcode}`),
        h("p", { class: "fac-prompt" }, f.now.prompt),
        tallyList(f.now.choices, sameAgain),
        h("p", { class: "fac-summary", role: "status" }, summary,
          f.first ? ` · ${state.answered} of ${state.player_count} revoted` : null),
        f.shift ? h("p", { class: "fac-shift" },
          `${f.shift.now_right} wrong → right · ${f.shift.now_wrong} right → wrong · ${f.shift.stayed_right} stayed right · ${f.shift.stayed_wrong} stayed wrong`,
          f.shift.changed != null ? ` · ${f.shift.changed} changed their answer` : null) : null,
        f.first && !sameAgain ? h("details", { class: "fac-first", open: true },
          h("summary", {}, `Vote 1 (${f.first.answered} answered): ${f.first.prompt}`),
          tallyList(f.first.choices, false)) : null,
        !open && !(peer?.round === 1) ? h("p", { class: "fac-note" }, REVEAL_NOTE[state.reveal_mode]) : null,
        peer?.round === 1 ? h("p", { class: "fac-note" }, "Nobody else sees these results.") : null,
        h("p", { class: "fac-controls" }, controls),
        f.next_prompt ? h("p", { class: "fac-next" }, "Up next: ", f.next_prompt) : null));
    clock?.start();
  }

  function bar(count, most, label) {
    return h("span", { class: "fac-bar" },
      h("span", { class: "fac-bar-label" }, label ?? ""),
      h("span", { class: "fac-bar-track" }, h("span", { class: "fac-bar-fill", style: { width: `${(100 * count) / most}%` } })),
      h("span", { class: "fac-bar-count" }, String(count)));
  }

  // Self-paced challenge -----------------------------------------------------
  // Players go through the kwiz alone, in their own shuffled order, with a
  // timer per kwestion. The host's screen is the high-score board. Answers
  // are shown to each player only once they've finished.

  let timeoutSentFor = null;

  function challenge(state) {
    if (role === "host") {
      if (state.phase === "finished") finished(state);
      else hostChallenge(state);
      return;
    }
    const me = state.me;
    if (me.finished) playerChallengeDone(state);
    else if (!me.started) playerChallengeReady(state);
    else if (state.kwestion) playerChallengeKwestion(state);
  }

  function hostChallenge(state) {
    const digits = [...state.shortcode].map((d) => h("span", { class: "digit" }, d));
    const board = state.leaderboard || [];
    show(
      h("header", { class: "stage-head" },
        h("p", { class: "stage-title" }, `${state.kwiz_title}: self-paced challenge`),
        h("button", {
          class: "button quiet small",
          onclick: () => { if (confirm("Close this challenge? Nobody else can join, and anyone still playing stops where they are.")) send("end"); },
          "data-testid": "close-challenge",
        }, "Close challenge")),
      h("section", { class: "challenge-board" },
        h("div", { class: "challenge-join" },
          h("p", { class: "lobby-how" }, "Finished? Go to ",
            h("a", { href: root.dataset.joinUrl, target: "_blank" }, bare(root.dataset.joinUrl)), " and enter"),
          h("div", { class: "lobby-join" },
            h("p", { class: "shortcode small", "aria-label": `Game code ${state.shortcode}` }, digits),
            joinQr()),
          shareLink(root.dataset.shareUrl),
          h("p", { class: "lobby-count" },
            `${state.finished_count} finished · ${state.playing.length} playing`
            + (state.waiting_count ? ` · ${state.waiting_count} getting ready` : "")),
          state.playing.length ? h("ul", { class: "challenge-playing" },
            state.playing.map((p) => h("li", {},
              h("span", {}, p.nickname),
              h("progress", { max: p.total || 1, value: p.answered, "aria-label": `${p.nickname}: ${p.answered} of ${p.total}` })))) : null),
        h("div", { class: "challenge-scores" },
          h("h2", {}, state.scored ? "High scores" : "Finished"),
          board.length
            ? h("ol", { class: "leaderboard" },
              board.map((p) => h("li", {},
                h("span", { class: "lb-name" }, p.nickname),
                state.scored ? h("span", { class: "lb-score" }, p.score.toLocaleString()) : null)))
            : h("p", {}, "No one has finished yet."))),
    );
  }

  function playerChallengeReady(state) {
    const me = state.me;
    show(h("section", { class: "stage-card", "data-testid": "challenge-ready" },
      h("h1", {}, `Ready, ${me.nickname}?`),
      h("p", {}, `${me.total} kwestion${me.total === 1 ? "" : "s"}, each with its own timer. Answer fast for more points. You'll see the right answers at the end.`),
      h("p", {}, h("button", {
        class: "button primary big",
        onclick: (e) => { e.currentTarget.disabled = true; send("begin"); },
        "data-testid": "begin-challenge",
      }, "Start"))));
  }

  function playerChallengeKwestion(state) {
    const k = state.kwestion;
    const key = `${k.position}:${k.number}`;
    const clock = countdown(k, () => {
      if (timeoutSentFor !== key) { timeoutSentFor = key; send("timeout"); }
    });
    show(
      h("header", { class: "stage-head" },
        h("p", { class: "stage-title" }, `Kwestion ${k.number} of ${k.total}`),
        state.scored ? h("p", { class: "stage-code" }, `${state.me.score.toLocaleString()} points`) : null),
      clock.wrap,
      ...prompt(k).filter(Boolean),
      h("div", { class: "tiles player-tiles" },
        k.choices.map((c, i) => h("button", {
          class: `tile tile-${i % 4}`,
          "data-testid": "answer-choice",
          onclick: (e) => {
            root.querySelectorAll(".player-tiles button").forEach((b) => { b.disabled = true; });
            e.currentTarget.classList.add("chosen");
            send("answer", { choice_id: c.id });
          },
        }, shape(i), body(c)))),
    );
    clock.start();
  }

  function playerChallengeDone(state) {
    const me = state.me;
    const done = h("p", {}, h("a", { class: "button primary", href: root.dataset.doneUrl }, "Done"));
    const headline = state.scored ? `${me.score.toLocaleString()} points` : "All done";
    const where = me.rank
      ? `Place ${me.rank} of ${me.finished_count} so far. Watch the board!`
      : state.phase === "finished" ? "The challenge closed before you finished." : "";
    show(h("section", { class: "stage-card challenge-done", "data-testid": "challenge-done" },
      h("h1", {}, headline),
      where ? h("p", {}, where) : null,
      h("h2", {}, "Your answers"),
      h("ol", { class: "review" }, me.review.map((r) => {
        const right = r.reveal_mode === "full";
        return h("li", {},
          h("p", { class: "review-prompt" }, r.prompt),
          h("ul", {}, r.choices.map((c) => {
            const mine = c.id === r.answered_choice_id;
            const mark = right ? (c.correctness >= 1 ? "✓ " : c.correctness > 0 ? "½ " : "") : "";
            return h("li", { class: [mine ? "mine" : "", right && c.correctness > 0 ? "right" : ""].join(" ").trim() || null },
              mark, c.body, mine ? h("span", { class: "review-you" }, " (your answer)") : null);
          })),
          r.answered_choice_id == null ? h("p", { class: "review-note" }, "Time ran out.") : null,
          right && r.points_awarded ? h("p", { class: "review-note" }, `+${r.points_awarded.toLocaleString()} points`) : null);
      })),
      done));
  }

  connect();
})();
