import { createServer } from 'node:http';
import { once } from 'node:events';

export async function start({ host = "127.0.0.1", port = 0 } = {}) {
  let account;
  const server = createServer(async (req, res) => {
    const url = new URL(req.url, 'http://localhost');
    const send = (status, body, type = 'text/plain') => {
      res.writeHead(status, { 'content-type': type });
      res.end(body);
    };
    if (url.pathname === '/health') return send(200, 'Ready');
    if (req.method === 'POST' && url.pathname === '/seed') {
      account = { onboarded: false, memory: '' };
      return send(200, '');
    }
    if (!account) return send(404, 'Missing account');
    if (req.method === 'POST' && url.pathname === '/onboarded') {
      account.onboarded = true;
      return send(200, '');
    }
    if (url.pathname === '/login') {
      res.setHeader('Set-Cookie', 'synthetic=1; Path=/; HttpOnly');
      res.writeHead(303, { Location: account.onboarded ? '/chat' : '/memory' });
      return res.end();
    }
    if (req.headers.cookie !== 'synthetic=1') return send(401, 'Sign-in required');
    if (url.pathname === '/chat') {
      return account.onboarded
        ? send(200, '<h1>Chat history</h1><p>Seeded message</p>', 'text/html')
        : send(409, 'Onboarding pending');
    }
    if (url.pathname !== '/memory') return send(404, 'Unknown route');
    if (req.method === 'POST') {
      let body = '';
      for await (const chunk of req) body += chunk;
      const data = new URLSearchParams(body);
      if (data.has('save')) {
        account.memory = data.get('memory');
        account.onboarded = true;
      }
      if (data.has('delete')) account.memory = '';
      res.writeHead(303, { Location: '/memory' });
      return res.end();
    }
    const escape = value => value.replace(/[&<>"]/g, char => (
      { '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;' }[char]
    ));
    return send(200, '<h1>' + (account.onboarded ? 'Memory' : 'Onboarding') + '</h1>' +
      '<p data-testid="memory">' + escape(account.memory) + '</p>' +
      '<form method="post"><label>Memory text <input name="memory" value="' + escape(account.memory) +
      '"></label><button name="save">Save</button>' +
      '<button type="button" onclick="document.querySelector(\'dialog\').showModal()">Delete</button>' +
      '<dialog><p>Delete this memory?</p><button name="delete">Confirm deletion</button>' +
      '<button type="button" onclick="document.querySelector(\'dialog\').close()">Cancel</button></dialog></form>', 'text/html');
  });
  server.listen(port, host);
  await once(server, 'listening');
  return {
    isolated: true,
    baseURL: 'http://127.0.0.1:' + server.address().port,
    close: () => new Promise((resolve, reject) => server.close(error => error ? reject(error) : resolve())),
  };
}
