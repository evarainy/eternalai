export class JsonResponse extends Response {
  constructor(body: BodyInit | null, init: ResponseInit = {}) {
    super(body, { ...init, headers: { 'Content-Type': 'application/json', ...Object.fromEntries(new Headers(init.headers)) } });
  }
}
