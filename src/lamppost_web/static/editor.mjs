// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// The template editor: a text field validated with parseTemplate, draggable boundary handles on a quarter-hour track,
// and a copy button. A handle is placed with the CSSOM (style.left), which the CSP allows. A boundary snaps to whole
// quarter hours and stays strictly between its neighbours, so the template always parses. A handle is also a
// keyboard slider: ArrowLeft and ArrowRight move it one quarter-hour, Home and End move it to its limits.

import { blocksFromCuts, clampCut, cutBounds, cutsOf, keyCut } from './explore.mjs';
import { formatTemplate, parseTemplate, SLOTS, slotLabel, TemplateError } from './template.mjs';

export class TemplateEditor {
  constructor({ input, error, track, copy, status }, { onTemplate }) {
    this.input = input;
    this.error = error;
    this.track = track;
    this.status = status;
    this.onTemplate = onTemplate;
    this.blocks = parseTemplate('');
    this.cuts = [];
    this.shownText = null;
    this.dragging = null;
    input.addEventListener('input', () => this.handleInput());
    copy.addEventListener('click', () => this.copy());
  }

  handleInput() {
    try {
      const blocks = parseTemplate(this.input.value);
      this.showError('');
      this.blocks = blocks;
      this.cuts = cutsOf(blocks);
      this.syncHandles();
      this.shownText = this.input.value;
      this.onTemplate(this.input.value);
    } catch (problem) {
      if (problem instanceof TemplateError) {
        this.showError(problem.rule);
      } else {
        throw problem;
      }
    }
  }

  showError(rule) {
    this.error.textContent = rule;
    this.error.classList.toggle('error', rule !== '');
  }

  // Shows a template text from the state (the server's default when the state has none). A text already shown is a
  // no-op, so a drag's own update does not rebuild the handle under the pointer.
  show(text) {
    if (text === this.shownText) return;
    this.shownText = text;
    if (document.activeElement !== this.input) this.input.value = text;
    try {
      this.blocks = parseTemplate(text);
      this.showError('');
    } catch (problem) {
      if (!(problem instanceof TemplateError)) throw problem;
      this.showError(problem.rule);
    }
    this.cuts = cutsOf(this.blocks);
    this.syncHandles();
  }

  // One handle per cut. Handles are rebuilt only when their number changes; a move only repositions them, so the
  // element that holds the pointer or the focus stays in the page.
  syncHandles() {
    if (this.track.children.length !== this.cuts.length) {
      this.track.replaceChildren(...this.cuts.map((_, index) => this.makeHandle(index)));
    }
    this.cuts.forEach((cut, index) => {
      const handle = this.track.children[index];
      const { low, high } = cutBounds(this.cuts, index);
      handle.dataset.slot = String(cut);
      handle.setAttribute('aria-valuemin', String(low));
      handle.setAttribute('aria-valuemax', String(high));
      handle.setAttribute('aria-valuenow', String(cut));
      handle.setAttribute('aria-valuetext', slotLabel(cut));
      handle.style.left = `${(cut / SLOTS) * 100}%`;
    });
  }

  makeHandle(index) {
    const handle = document.createElement('div');
    handle.className = 'handle';
    handle.dataset.testid = `boundary-${index}`;
    handle.setAttribute('role', 'slider');
    handle.setAttribute('aria-label', `Block boundary ${index + 1}`);
    handle.tabIndex = 0;
    handle.addEventListener('pointerdown', (event) => this.startDrag(event, index));
    handle.addEventListener('pointermove', (event) => this.moveDrag(event));
    handle.addEventListener('pointerup', () => this.endDrag());
    handle.addEventListener('pointercancel', () => this.endDrag());
    handle.addEventListener('keydown', (event) => this.handleKey(event, index));
    return handle;
  }

  startDrag(event, index) {
    this.dragging = index;
    event.currentTarget.setPointerCapture(event.pointerId);
  }

  moveDrag(event) {
    if (this.dragging === null) return;
    const rect = this.track.getBoundingClientRect();
    if (rect.width === 0) return;
    const raw = Math.round(((event.clientX - rect.left) / rect.width) * SLOTS);
    this.setCut(this.dragging, clampCut(this.cuts, this.dragging, raw));
  }

  endDrag() {
    this.dragging = null;
  }

  handleKey(event, index) {
    const cut = keyCut(this.cuts, index, event.key);
    if (cut === null) return;
    event.preventDefault();
    this.setCut(index, cut);
  }

  // Moves one boundary to a slot the caller has already kept inside its bounds, then shows and reports the template.
  setCut(index, cut) {
    if (cut === this.cuts[index]) return;
    this.cuts[index] = cut;
    this.blocks = blocksFromCuts(this.cuts);
    const text = formatTemplate(this.blocks);
    this.input.value = text;
    this.shownText = text;
    this.showError('');
    this.syncHandles();
    this.onTemplate(text);
  }

  async copy() {
    const text = formatTemplate(this.blocks);
    try {
      await navigator.clipboard.writeText(text);
      this.status.textContent = 'Template copied.';
    } catch {
      this.status.textContent = 'The clipboard is not available here.';
    }
  }
}
