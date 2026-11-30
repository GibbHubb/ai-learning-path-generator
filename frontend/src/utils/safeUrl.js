// AP50 review — resource URLs come from model output. React does not block a
// `javascript:` or `data:` href, so a URL only ever becomes a link when it is
// plain http(s). Everything else renders as text.
const HTTP_URL = /^https?:\/\//i;

export function isHttpUrl(url) {
    return typeof url === 'string' && HTTP_URL.test(url);
}
