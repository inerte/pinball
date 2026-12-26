import { createServer } from 'node:http';
import { writeFile } from 'node:fs/promises';
import { join } from 'node:path';

export async function start({ workDir, host = '127.0.0.1', port = 0 }) {
  const tasks = new Map();
  const server = createServer(async (request,response) => {
    try {
      let status = 200;
      let body;
      const path = request.url;
      if (path === '/health') {
        response.writeHead(200, {'content-type':'text/plain'});
        response.end('Ready');
        return;
      }
      if (request.method === 'POST' && path === '/tasks') {
        let payload = '';
        for await (const chunk of request) payload += chunk;
        const { name } = JSON.parse(payload);
        tasks.set(name, {name, done:false, archived:false});
        body = tasks.get(name);
      } else if (request.method === 'POST' && path === '/export') {
        await writeFile(join(workDir,'tasks.json'),JSON.stringify([...tasks.values()]));
        body = {exported:tasks.size};
      } else {
        const match = /^\/tasks\/([^/]+)(?:\/(complete|archive))?$/.exec(path);
        const task = match && tasks.get(decodeURIComponent(match[1]));
        if (!task) { status = 404; body = {}; }
        else {
          if (request.method === 'POST' && match[2] === 'complete') task.done = true;
          if (request.method === 'POST' && match[2] === 'archive') task.archived = true;
          body = task;
        }
      }
      response.writeHead(status, {'content-type':'application/json'});
      response.end(JSON.stringify(body));
    } catch {
      response.writeHead(400);
      response.end();
    }
  });
  await new Promise((resolve,reject) => server.once('error',reject).listen(port,host,resolve));
  return {baseURL:'http://127.0.0.1:'+server.address().port,close:()=>new Promise(resolve=>server.close(resolve))};
}
