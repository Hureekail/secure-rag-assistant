/** An event as the back end writes it. */
export function eventText(name: string, data: unknown): string {
  return `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`
}

/** A question's event stream, read by the page as it arrives. */
export function eventStream(body: BodyInit): Response {
  return new Response(body, { headers: { 'Content-Type': 'text/event-stream' } })
}

/** The stream of an answered question. */
export function answered(message: unknown): Response {
  return eventStream(eventText('step', 'clean') + eventText('message', message))
}
