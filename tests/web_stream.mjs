// Run with Node.js 22.7+ using node --test tests/web_stream.mjs.
import assert from 'node:assert/strict'
import test from 'node:test'
import {readStream} from '../src/nimbusdesk/web/api.js'

function stream(text, split = false) {
  const bytes = new TextEncoder().encode(text)
  return new ReadableStream({
    start(controller) {
      if (split) {
        for (const byte of bytes) controller.enqueue(Uint8Array.of(byte))
      } else {
        controller.enqueue(bytes)
      }
      controller.close()
    }
  })
}

for (const split of [true, false]) {
  test(split ? 'UTF-8 and CRLF split across chunks' : 'multiple events in one chunk', async () => {
    const body = stream(
      'event: started\ndata: {"conversation_id":"id"}\n\n' +
      'event: answer_delta\r\ndata: {"text":"Привет"}\r\n\r\n' +
      'event: done\ndata: {"answer":"Привет"}\n\n', split)
    const events = []
    const result = await readStream(body, (...args) => events.push(args), 'trace')
    assert.deepEqual(events, [
      ['started', {conversation_id:'id'}],
      ['answer_delta', {text:'Привет'}]
    ])
    assert.deepEqual(result, {trace_id:'trace', answer:'Привет'})
    assert.equal(body.locked, false)
  })
}

test('a stream error does not become an answer', async () => {
  const body = stream('event: error\ndata: {"reason":"llm_not_configured","status":503}\n\n')
  await assert.rejects(readStream(body, assert.fail), /LLM_API_KEY/)
  assert.equal(body.locked, false)
})

test('a partial stream is not a completed answer', async () => {
  const body = stream('event: answer_delta\ndata: {"text":"Часть"}\n\n')
  await assert.rejects(readStream(body, () => {}), /Поток прервался/)
})
