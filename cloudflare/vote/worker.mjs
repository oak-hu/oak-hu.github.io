import html from './page.html';
import { DurableObject } from 'cloudflare:workers';

const headers = {'Cache-Control':'private, no-store', 'X-Content-Type-Options':'nosniff'};
const json = (data, status=200) => Response.json(data, {status, headers});
const fail = (message, status=400) => json({error:message}, status);

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (['/vote','/vote/'].includes(url.pathname) && ['GET','HEAD'].includes(request.method))
      return new Response(request.method === 'HEAD' ? null : html, {headers:{...headers,'Content-Type':'text/html; charset=utf-8','Referrer-Policy':'no-referrer'}});
    if (url.pathname !== '/vote/api') return fail('Page not found.',404);
    if (request.method === 'POST' && (request.headers.get('Origin') !== url.origin || request.headers.get('Content-Type') !== 'application/json'))
      return fail('Use the voting page to submit.',403);
    return env.ROOM.getByName('public').fetch(request);
  }
};

export class VoteRoom extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.sql = ctx.storage.sql;
    this.sql.exec(`CREATE TABLE IF NOT EXISTS room (id INTEGER PRIMARY KEY, round INTEGER, deadline INTEGER, previous TEXT);
      INSERT OR IGNORE INTO room VALUES (1,1,0,NULL);
      CREATE TABLE IF NOT EXISTS ballot (token TEXT PRIMARY KEY, name TEXT COLLATE NOCASE UNIQUE, vote TEXT, mode TEXT);`);
  }

  result() {
    const [tally] = this.sql.exec("SELECT sum(vote='Yes') AS yes, sum(vote='No') AS no, max(mode='De-anon') AS counts FROM ballot").toArray();
    return tally.counts ? {yes:tally.yes, no:tally.no} : {ballots:this.sql.exec('SELECT name,vote FROM ballot ORDER BY name COLLATE NOCASE').toArray()};
  }

  async fetch(req) {
    let action = {};
    if (req.method === 'POST') {
      const raw = await req.text();
      if (raw.length > 1024) return fail('Request too large.',413);
      try { action = JSON.parse(raw); } catch { return fail('Invalid ballot.'); }
      if (!action || !['vote','next'].includes(action.type)) return fail('Unknown action.');
    } else if (req.method !== 'GET') return fail('Unsupported request.',405);

    const token = req.headers.get('Authorization')?.match(/^Bearer ([a-f0-9-]{36})$/i)?.[1];
    const now = Date.now();
    let {round,deadline,previous} = this.sql.exec('SELECT * FROM room').one();
    const closed = () => deadline > 0 && now >= deadline;
    if (action.type) {
      if (!token) return fail('Rejoin before voting.',403);
      if (action.round !== round) return fail('The round has changed.',409);
      if (action.type === 'next') {
        if (!closed()) return fail('Voting is still open.',409);
        previous = JSON.stringify({round,result:this.result()});
        round++;
        deadline = 0;
        this.ctx.storage.transactionSync(() => {
          this.sql.exec('UPDATE room SET round=?, deadline=0, previous=?',round,previous);
          this.sql.exec('DELETE FROM ballot');
        });
      } else {
        if (closed()) return fail('Voting has closed.',409);
        const name = typeof action.name === 'string' && action.name.trim();
        if (!name || name.length > 40 || /[\u0000-\u001f]/.test(name) || !['Yes','No'].includes(action.vote) || !['Anon','De-anon'].includes(action.mode)) return fail('Enter a name and select both choices.');
        if (this.sql.exec('SELECT 1 FROM ballot WHERE name=? AND token<>?',name,token).toArray().length) return fail('That name is in use. Please use a different name.',409);
        this.ctx.storage.transactionSync(() => {
          this.sql.exec('INSERT OR REPLACE INTO ballot VALUES (?,?,?,?)',token,name,action.vote,action.mode);
          if (!deadline) {
            deadline = now + 60000;
            this.sql.exec('UPDATE room SET deadline=?',deadline);
          }
        });
      }
    }
    const mine = token && this.sql.exec('SELECT name,vote,mode FROM ballot WHERE token=?',token).toArray()[0];
    return json({round,deadline,now,closed:closed(),submitted:this.sql.exec('SELECT count(*) AS n FROM ballot').one().n,
      mine:mine || null, result:closed() ? this.result() : null, previous:previous && JSON.parse(previous)});
  }
}
