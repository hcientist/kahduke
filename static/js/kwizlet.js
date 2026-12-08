// Studying a kwizlet: flashcards, a practice test, or the matching game.
// Everything happens in the browser from the cards on the page; nothing is
// sent back to the server.
(() => {
  const root = document.getElementById("study");
  const cards = JSON.parse(document.getElementById("cards").textContent);
  const mode = root.dataset.mode;
  const kwizletId = root.dataset.kwizlet;

  function h(tag, attrs = {}, ...children) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else if (k === "class") el.className = v;
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (const c of children.flat()) {
      if (c != null && c !== false) el.append(c.nodeType ? c : String(c));
    }
    return el;
  }

  function show(...nodes) {
    root.replaceChildren(...nodes);
  }

  function shuffled(list) {
    const a = [...list];
    for (let i = a.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [a[i], a[j]] = [a[j], a[i]];
    }
    return a;
  }

  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

  if (!cards.length) {
    show(h("p", { class: "empty" }, "This kwizlet has no cards yet."));
    return;
  }

  // --- Flashcards --------------------------------------------------------------

  function flashcards() {
    let termFirst = true;
    let deck = [];
    let index = 0;
    let flipped = false;
    let learning = [];
    let known = 0;

    function start(list, shuffle) {
      deck = shuffle ? shuffled(list) : [...list];
      index = 0;
      flipped = false;
      learning = [];
      known = 0;
      render();
    }

    function sort(gotIt) {
      if (gotIt) known += 1;
      else learning.push(deck[index]);
      index += 1;
      flipped = false;
      render();
    }

    function onKey(e) {
      if (mode !== "cards" || e.target.closest("input, textarea, select")) return;
      if (index >= deck.length) return;
      if (e.key === " " || e.key === "Enter") {
        if (e.target.closest("button")) return; // the button handles it
        e.preventDefault();
        flipped = !flipped;
        render();
      } else if (e.key === "ArrowRight") sort(true);
      else if (e.key === "ArrowLeft") sort(false);
    }
    document.addEventListener("keydown", onKey);

    function render() {
      if (index >= deck.length) return summary();
      const card = deck[index];
      const front = termFirst ? card.term : card.definition;
      const back = termFirst ? card.definition : card.term;
      const face = h("button", {
        class: `flashcard${flipped ? " flipped" : ""}`,
        type: "button",
        "aria-label": flipped ? `Showing the back: ${back}. Press to see the front.` : `Showing the front: ${front}. Press to flip.`,
        "data-testid": "flashcard",
        onclick: () => { flipped = !flipped; render(); face.focus(); },
      },
        h("span", { class: "flashcard-side" }, flipped ? (termFirst ? "Definition" : "Term") : (termFirst ? "Term" : "Definition")),
        h("span", { class: "flashcard-text" }, flipped ? back : front));
      show(
        h("div", { class: "study-bar" },
          h("p", { class: "study-progress" }, `Card ${index + 1} of ${deck.length}`),
          h("progress", { max: deck.length, value: index, "aria-hidden": "true" })),
        face,
        h("div", { class: "flash-sort" },
          h("button", { class: "button", type: "button", onclick: () => sort(false), "data-testid": "still-learning" }, "← Still learning"),
          h("button", { class: "button primary", type: "button", onclick: () => sort(true), "data-testid": "got-it" }, "Got it →")),
        h("div", { class: "flash-options" },
          h("label", {},
            h("input", { type: "checkbox", checked: !termFirst, onchange: (e) => { termFirst = !e.target.checked; render(); } }),
            " Show the definition first"),
          h("button", { class: "button quiet small", type: "button", onclick: () => start(cards, true) }, "Shuffle and restart")),
        h("p", { class: "help" }, "Space flips the card; the arrow keys sort it."),
      );
    }

    function summary() {
      const again = learning.length;
      show(h("section", { class: "study-done", "data-testid": "flash-done" },
        h("h2", {}, again ? "Round done" : "You know them all!"),
        h("p", {}, `${plural(known, "card")} known, ${again} still learning.`),
        h("div", { class: "actions" },
          again ? h("button", { class: "button primary", type: "button", onclick: () => start(learning, true) },
            `Go again with the ${plural(again, "card")} you're learning`) : null,
          h("button", { class: again ? "button" : "button primary", type: "button", onclick: () => start(cards, true) }, "Start over with every card"))));
    }

    start(cards, false);
  }

  // --- Test ----------------------------------------------------------------------

  function normalize(text) {
    return text
      .normalize("NFD").replace(/[̀-ͯ]/g, "")
      .toLowerCase()
      .replace(/[^\p{L}\p{N}\s]/gu, " ")
      .replace(/\s+/g, " ")
      .trim()
      .replace(/^(the|a|an) /, "");
  }

  function test() {
    const terms = new Set(cards.map((c) => c.term)).size;
    const defs = new Set(cards.map((c) => c.definition)).size;
    const canChoose = Math.min(terms, defs) >= 2;

    function setup() {
      const count = h("input", { type: "number", id: "test-count", min: 1, max: cards.length, value: Math.min(cards.length, 20) });
      const types = [
        ["choice", "Multiple choice", canChoose],
        ["written", "Written", true],
        ["truefalse", "True or false", canChoose],
      ].map(([value, label, ok]) => h("label", {},
        h("input", { type: "checkbox", name: "types", value, checked: ok, disabled: !ok }), ` ${label}`));
      const answerWith = h("select", { id: "test-answer" },
        h("option", { value: "term" }, "Terms (you're shown the definition)"),
        h("option", { value: "definition" }, "Definitions (you're shown the term)"),
        h("option", { value: "both" }, "A mix of both"));
      const error = h("p", { class: "errorlist", role: "alert" });
      show(h("form", {
        class: "stack test-setup",
        "data-testid": "test-setup",
        onsubmit: (e) => {
          e.preventDefault();
          const picked = [...root.querySelectorAll("input[name=types]:checked")].map((i) => i.value);
          if (!picked.length) { error.textContent = "Pick at least one kind of question."; return; }
          const n = Math.max(1, Math.min(cards.length, Number(count.value) || cards.length));
          run(build(n, picked, answerWith.value));
        },
      },
        h("div", {}, h("label", { for: "test-count" }, `Questions (out of ${cards.length} cards)`), count),
        h("fieldset", { class: "visibility" }, h("legend", {}, "Kinds of question"), types),
        h("div", {}, h("label", { for: "test-answer" }, "Answer with"), answerWith),
        canChoose ? null : h("p", { class: "help" }, "Multiple choice and true or false need at least two different cards."),
        error,
        h("button", { class: "button primary", type: "submit" }, "Make my test")));
    }

    function build(n, types, answerWith) {
      return shuffled(cards).slice(0, n).map((card, i) => {
        const ask = answerWith === "both" ? (Math.random() < 0.5 ? "term" : "definition") : answerWith;
        const shownSide = ask === "term" ? "definition" : "term";
        const type = types[i % types.length];
        const q = { card, type, prompt: card[shownSide], answer: card[ask], ask };
        const others = [...new Set(cards.map((c) => c[ask]).filter((x) => x !== q.answer))];
        if (type === "choice") {
          q.choices = shuffled([q.answer, ...shuffled(others).slice(0, 3)]);
        } else if (type === "truefalse") {
          q.truth = Math.random() < 0.5;
          q.offered = q.truth ? q.answer : shuffled(others)[0];
        }
        return q;
      }).sort((a, b) => types.indexOf(a.type) - types.indexOf(b.type));
    }

    function run(questions) {
      const items = questions.map((q, i) => {
        const name = `q${i}`;
        const label = q.ask === "term" ? "Which term goes with this?" : "What's the definition?";
        let field;
        if (q.type === "choice") {
          field = h("fieldset", { class: "test-choices" },
            h("legend", { class: "visually-hidden" }, label),
            q.choices.map((c) => h("label", {}, h("input", { type: "radio", name, value: c }), ` ${c}`)));
        } else if (q.type === "written") {
          field = h("div", {}, h("label", { for: name, class: "visually-hidden" }, label),
            h("input", { type: "text", id: name, name, autocomplete: "off", autocapitalize: "off", spellcheck: "false" }));
        } else {
          field = h("fieldset", { class: "test-choices tf" },
            h("legend", {}, h("span", { class: "tf-offer" }, q.offered), h("span", { class: "visually-hidden" }, ": is that right?")),
            h("label", {}, h("input", { type: "radio", name, value: "true" }), " True"),
            h("label", {}, h("input", { type: "radio", name, value: "false" }), " False"));
        }
        return h("li", { class: `test-q test-${q.type}`, "data-testid": "test-question" },
          h("p", { class: "test-kind" }, { choice: "Multiple choice", written: "Written", truefalse: "True or false" }[q.type]),
          h("p", { class: "test-prompt" }, q.prompt),
          h("p", { class: "help" }, q.type === "truefalse" ? (q.ask === "term" ? "Is this the matching term?" : "Is this the matching definition?") : label),
          field,
          h("div", { class: "test-feedback", "aria-live": "polite" }));
      });
      const form = h("form", {
        class: "test-form",
        onsubmit: (e) => { e.preventDefault(); grade(questions, items, form); },
      },
        h("ol", { class: "test-list" }, items),
        h("div", { class: "actions" },
          h("button", { class: "button primary", type: "submit", "data-testid": "check-test" }, "Check my answers")));
      show(form);
      items[0]?.querySelector("input")?.focus();
    }

    function grade(questions, items, form) {
      let right = 0;
      const score = h("p", { class: "test-score", role: "status", tabindex: "-1", "data-testid": "test-score" });
      const update = () => {
        const pct = Math.round((100 * right) / questions.length);
        score.textContent = `${right} of ${questions.length} right (${pct}%)`;
      };
      questions.forEach((q, i) => {
        const li = items[i];
        const value = (li.querySelector(`input[name=q${i}]:checked`) || li.querySelector(`input[type=text]`))?.value ?? "";
        let ok;
        if (q.type === "written") ok = value.trim() !== "" && normalize(value) === normalize(q.answer);
        else if (q.type === "choice") ok = value === q.answer;
        else ok = value !== "" && (value === "true") === q.truth;
        if (ok) right += 1;
        li.querySelectorAll("input").forEach((input) => {
          input.disabled = true;
          // Mark the picked choice and the right one, since disabled radios
          // are hard to read.
          const label = input.closest("label");
          if (!label || input.type !== "radio") return;
          if (input.checked) label.classList.add("picked");
          const correct = q.type === "choice" ? input.value === q.answer : (input.value === "true") === q.truth;
          if (correct) label.classList.add("correct");
        });
        li.classList.add(ok ? "right" : "wrong");
        const feedback = li.querySelector(".test-feedback");
        const answerLine = q.type === "truefalse"
          ? (q.truth ? "Yes, that's the one." : `No: it's “${q.answer}”.`)
          : `Answer: ${q.answer}`;
        feedback.replaceChildren(
          h("strong", {}, ok ? "✓ Right. " : value ? "✗ Not quite. " : "✗ Skipped. "),
          ok && q.type !== "truefalse" ? null : answerLine);
        if (!ok && q.type === "written" && value.trim()) {
          // A written answer can be right in other words; let them say so.
          const fix = h("button", {
            class: "button quiet small", type: "button",
            onclick: () => {
              right += 1;
              update();
              li.classList.replace("wrong", "right");
              feedback.replaceChildren(h("strong", {}, "✓ Counted as right. "), answerLine);
            },
          }, "I was right");
          feedback.append(" ", fix);
        }
      });
      update();
      form.querySelector(".actions").replaceChildren(
        h("button", { class: "button primary", type: "button", onclick: () => run(questions.map((q) => ({ ...q, choices: q.choices && shuffled(q.choices) }))) }, "Retake this test"),
        h("button", { class: "button", type: "button", onclick: setup }, "Make a new test"));
      form.prepend(score);
      score.focus();
    }

    setup();
  }

  // --- Match -------------------------------------------------------------------

  function match() {
    const PAIRS = 6;
    const PENALTY_MS = 1000;
    const status = h("p", { class: "visually-hidden", role: "status" });

    function bestKey(n) { return `kwizlet-${kwizletId}-match-best-${n}`; }

    function ready() {
      const n = Math.min(PAIRS, cards.length);
      const best = Number(localStorage.getItem(bestKey(n))) || null;
      show(h("section", { class: "study-done", "data-testid": "match-ready" },
        h("h2", {}, `Match ${n} pairs`),
        h("p", {}, "Tap a term, then its definition (or the other way round). Every wrong pair adds a second to your time."),
        best ? h("p", {}, `Your best: ${(best / 1000).toFixed(1)} seconds`) : null,
        h("button", { class: "button primary big", type: "button", onclick: play, "data-testid": "start-match" }, "Start")));
    }

    function play() {
      const round = shuffled(cards).slice(0, PAIRS);
      const tiles = shuffled(round.flatMap((c) => [
        { id: c.id, text: c.term, side: "term" },
        { id: c.id, text: c.definition, side: "definition" },
      ]));
      let picked = null;
      let left = round.length;
      let penalty = 0;
      const started = performance.now();
      const clock = h("p", { class: "match-clock", "aria-hidden": "true" }, "0.0");
      const timer = setInterval(() => {
        clock.textContent = ((performance.now() - started + penalty) / 1000).toFixed(1);
      }, 100);

      const buttons = tiles.map((tile) => {
        const b = h("button", {
          class: `match-tile match-${tile.side}`, type: "button", "aria-pressed": "false",
          "data-testid": "match-tile", "data-card": tile.id,
          onclick: () => choose(tile, b),
        }, tile.text);
        return b;
      });

      function choose(tile, button) {
        if (picked?.button === button) {
          button.setAttribute("aria-pressed", "false");
          picked = null;
          return;
        }
        if (!picked) {
          picked = { tile, button };
          button.setAttribute("aria-pressed", "true");
          return;
        }
        const first = picked;
        picked = null;
        first.button.setAttribute("aria-pressed", "false");
        if (first.tile.id === tile.id && first.tile.side !== tile.side) {
          for (const b of [first.button, button]) {
            b.classList.add("matched");
            b.disabled = true;
          }
          left -= 1;
          status.textContent = `Matched. ${plural(left, "pair")} left.`;
          if (!left) finish();
          else root.querySelector(".match-tile:not(:disabled)")?.focus();
        } else {
          penalty += PENALTY_MS;
          status.textContent = "Not a pair. Plus one second.";
          for (const b of [first.button, button]) {
            b.classList.add("miss");
            setTimeout(() => b.classList.remove("miss"), 450);
          }
        }
      }

      function finish() {
        clearInterval(timer);
        const ms = performance.now() - started + penalty;
        const key = bestKey(round.length);
        const best = Number(localStorage.getItem(key)) || Infinity;
        const record = ms < best;
        if (record) localStorage.setItem(key, String(Math.round(ms)));
        show(h("section", { class: "study-done", "data-testid": "match-done" },
          h("h2", {}, `${(ms / 1000).toFixed(1)} seconds`),
          h("p", {}, record
            ? (best === Infinity ? "Your first time. Now beat it!" : "A new best time!")
            : `Your best is ${(best / 1000).toFixed(1)} seconds.`),
          penalty ? h("p", {}, `Including ${plural(penalty / PENALTY_MS, "second")} for wrong pairs.`) : null,
          h("button", { class: "button primary big", type: "button", onclick: play, "data-testid": "match-again" }, "Play again")));
        root.querySelector("[data-testid=match-again]").focus();
      }

      show(clock, status, h("div", { class: "match-grid" }, buttons));
      buttons[0].focus();
    }

    ready();
  }

  ({ cards: flashcards, test, match })[mode]();
})();
