import { createServer } from 'node:http';
import { DatabaseSync } from 'node:sqlite';
import { join } from 'node:path';

export async function start({ workDir }) {
  const db = new DatabaseSync(join(workDir, 'app.sqlite'));
  db.exec('CREATE TABLE accounts (id TEXT PRIMARY KEY, balance INTEGER NOT NULL); CREATE TABLE transfers (sender TEXT, recipient TEXT, amount INTEGER, fee INTEGER)');
  const balance = id => db.prepare('SELECT balance FROM accounts WHERE id = ?').get(id)?.balance;
  const currency = cents => '$' + (cents / 100).toFixed(2);
  const server = createServer(async (req, res) => {
    const reply = (status, body, type='application/json') => {
      res.writeHead(status, { 'content-type': type });
      res.end(type === 'application/json' ? JSON.stringify(body) : body);
    };
    const account = req.url.match(/^\/accounts\/(Alice|Bob)$/);
    if (account && req.method === 'GET') return reply(200,{ balance: balance(account[1]) });
    const user = /(?:^|;\s*)user=(Alice|Bob)(?:;|$)/.exec(req.headers.cookie ?? '')?.[1];
    if (req.url === '/session') return reply(200, { user });
    if (!user) return reply(401,{error:'Sign in required'});
    let message = '';
    if (req.url === '/transfer' && req.method === 'POST') {
      let body = '';
      for await (const chunk of req) body += chunk;
      const form = new URLSearchParams(body);
      const recipient = form.get('recipient');
      const amount = Number(form.get('amount'));
      if (!['Alice','Bob'].includes(recipient) || recipient === user || !Number.isSafeInteger(amount) || amount <= 0) {
        return reply(400,{error:'Invalid transfer'});
      }
      const fee = process.env.BANKING_DEFECT === '1' ? 100 : 0;
      if (balance(user) < amount + fee) message = 'Insufficient funds';
      else {
        db.exec('BEGIN');
        try {
          db.prepare('UPDATE accounts SET balance = balance - ? WHERE id = ?').run(amount + fee,user);
          db.prepare('UPDATE accounts SET balance = balance + ? WHERE id = ?').run(amount,recipient);
          db.prepare('INSERT INTO transfers VALUES (?,?,?,?)').run(user,recipient,amount,fee);
          db.exec('COMMIT');
        } catch (error) { db.exec('ROLLBACK'); throw error; }
        message = 'Transfer complete';
      }
    }
    const transfer = req.url === '/transfer' && req.method === 'GET';
    const page = transfer ? '<h1>Transfer</h1><form method="post"><label for="recipient">Recipient</label><select id="recipient" name="recipient"><option>Alice</option><option>Bob</option></select><label>Amount <input name="amount" inputmode="numeric"></label><button>Send</button></form>'
      : '<h1>Account Summary</h1><p data-testid="name">'+user+'</p><p data-testid="balance">'+currency(balance(user))+'</p><a href="/transfer">Transfer</a><p data-testid="activity">Recent activity loaded</p>';
    reply(200,'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="color-scheme" content="light dark"><title>Banking</title><main>'+page+(message ? '<p role="status">'+message+'</p>' : '')+'</main></html>','text/html');
  });
  await new Promise((resolve, reject) => server.once('error',reject).listen(0,'127.0.0.1',resolve));
  return {baseURL:'http://127.0.0.1:'+server.address().port, close:async () => {
    await new Promise(resolve => server.close(resolve));
    db.close();
  }};
}
