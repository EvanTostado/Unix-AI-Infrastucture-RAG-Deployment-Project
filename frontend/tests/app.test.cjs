const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const vm = require('node:vm');

class Element {
  constructor(tag = 'div') {
    this.tagName = tag;
    this.children = [];
    this.listeners = {};
    this.value = 'submitted input';
    this.hidden = true;
    this.attributes = {};
  }
  set textContent(value) { this.text = value; this.children = []; }
  get textContent() { return this.text; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute(key, value) { this.attributes[key] = value; }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  focus() {}
}

function setup(responses) {
  const ids = ['help-form', 'question', 'code', 'error', 'load-example', 'submit',
    'response-panel', 'status', 'answer', 'validation', 'sources-panel', 'retrieved-sources'];
  const nodes = Object.fromEntries(ids.map(id => [id, Object.assign(new Element(), { id })]));
  const requests = [];
  const context = {
    document: {
      querySelector: selector => nodes[selector.slice(1)],
      getElementById: id => nodes[id],
      createElement: tag => new Element(tag)
    },
    window: { sampleResponses: { example: { question: 'Example?', code: 'example()', error: 'TypeError' } } },
    fetch: async (url, options) => {
      requests.push({ url, options });
      const response = responses.shift();
      if (response instanceof Error) throw response;
      return response;
    }
  };
  vm.runInNewContext(readFileSync(join(__dirname, '../app.js'), 'utf8'), context);
  return {
    nodes, requests,
    submit: () => nodes['help-form'].listeners.submit({ preventDefault() {} }),
    example: () => nodes['load-example'].listeners.click()
  };
}

function response(payload, ok = true) {
  return { ok, json: async () => payload };
}

const good = {
  status: 'ok', message: '',
  sections: [{ title: 'Fix', text: 'Convert the number.', code: 'str(25)' }],
  sources: [
    { chunk_id: 'one', file_name: 'book.pdf', title: '<img src=x onerror=alert(1)>' },
    { chunk_id: 'two', file_name: 'second.pdf' },
    { chunk_id: 'one', file_name: 'book.pdf' }
  ]
};

test('renders returned sources as text, keeps retrieval order, and deduplicates chunk IDs', async () => {
  const app = setup([response(good)]);
  await app.submit();
  const list = app.nodes['retrieved-sources'];
  assert.equal(app.nodes['sources-panel'].hidden, false);
  assert.equal(list.children.length, 2);
  assert.equal(list.children[0].textContent, '<img src=x onerror=alert(1)> — book.pdf');
  assert.equal(list.children[0].children.length, 0);
  assert.equal(list.children[1].textContent, 'second.pdf');
  assert.equal(app.requests[0].url, '/api/ask');
  assert.equal(JSON.parse(app.requests[0].options.body).code, 'submitted input');
  assert.equal(app.nodes.submit.disabled, false);
});

test('a subsequent insufficient-context response clears previous sources and explanation', async () => {
  const app = setup([response(good), response({ status: 'insufficient_context', message: 'No context', sections: [], sources: [] })]);
  await app.submit();
  await app.submit();
  assert.equal(app.nodes['sources-panel'].hidden, true);
  assert.equal(app.nodes['retrieved-sources'].children.length, 0);
  assert.equal(app.nodes.answer.children.length, 0);
  assert.equal(app.nodes.status.textContent, 'No context');
});

test('mock responses display their notice and explanation with no retrieved context', async () => {
  const app = setup([response({ ...good, status: 'mock', message: 'Development mock: no AI/retrieval ran.', sources: [] })]);
  await app.submit();
  assert.equal(app.nodes['sources-panel'].hidden, true);
  assert.match(app.nodes.status.textContent, /no AI\/retrieval ran/);
  assert.ok(app.nodes.answer.children.length > 0);
});

test('upstream failures preserve inputs and restore controls without showing sources', async () => {
  const app = setup([response({ ...good, status: 'unavailable', message: 'Service unavailable' }, false)]);
  await app.submit();
  assert.equal(app.nodes['sources-panel'].hidden, true);
  assert.equal(app.nodes.answer.children.length, 0);
  assert.equal(app.nodes.status.textContent, 'Service unavailable');
  assert.equal(app.nodes.code.value, 'submitted input');
  assert.equal(app.nodes.code.readOnly, false);
  assert.equal(app.nodes.submit.disabled, false);
  assert.equal(app.nodes['response-panel'].attributes['aria-busy'], 'false');
});

test('loading an example clears previous sources', async () => {
  const app = setup([response(good)]);
  await app.submit();
  app.example();
  assert.equal(app.nodes['sources-panel'].hidden, true);
  assert.equal(app.nodes['retrieved-sources'].children.length, 0);
  assert.equal(app.nodes.question.value, 'Example?');
});

test('network errors clear stale results and restore controls', async () => {
  const app = setup([response(good), new Error('Connection failed')]);
  await app.submit();
  await app.submit();
  assert.equal(app.nodes['sources-panel'].hidden, true);
  assert.equal(app.nodes.answer.children.length, 0);
  assert.match(app.nodes.status.textContent, /Could not retrieve/);
  assert.equal(app.nodes.submit.disabled, false);
});
