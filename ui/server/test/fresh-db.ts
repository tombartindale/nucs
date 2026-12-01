// Runs before each test file (vitest setupFiles): gives the file a database of its own on the
// Postgres server DATABASE_URL points at, and drops it after the file. Without this every file
// and every run shared one database, so prefs one test saved and jobs one left queued changed
// what the next saw (a contract run's 16 parallel jobs showing up in jobs.test.ts).
import { randomBytes } from 'node:crypto';
import pg from 'pg';
import { afterAll, beforeAll } from 'vitest';

const server = process.env.DATABASE_URL;

if (server) {
  const name = `nucs_test_${randomBytes(6).toString('hex')}`;
  const admin = async (sql: string) => {
    const c = new pg.Client({ connectionString: server });
    await c.connect();
    try { await c.query(sql); } finally { await c.end(); }
  };
  beforeAll(async () => {
    await admin(`CREATE DATABASE ${name}`);
    const url = new URL(server);
    url.pathname = `/${name}`;
    // Read when each backend, app or worker starts, so everything in this file lands here;
    // a backend's child process inherits it too.
    process.env.DATABASE_URL = url.toString();
  });
  // Registered first, so it runs after the file's own afterAll hooks have stopped its backends.
  // FORCE drops it even if something in the file left a connection open.
  afterAll(async () => {
    process.env.DATABASE_URL = server;
    await admin(`DROP DATABASE IF EXISTS ${name} WITH (FORCE)`);
  });
}
