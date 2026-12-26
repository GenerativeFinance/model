import test from 'node:test';
import assert from 'node:assert/strict';
import { openD1 } from './_lib/d1.mjs';

const { downloadTemplate } = await import(`./${process.env.VARIANT}/template-download.ts`);

const DB = openD1(`
  CREATE TABLE licenses (id TEXT, org_id TEXT, template_id TEXT, version_limit INTEGER, revoked_at INTEGER, expires_at INTEGER);
  CREATE TABLE template_releases (template_id TEXT, version INTEGER, object_key TEXT);
  INSERT INTO licenses VALUES ('l1','ok','dcf',2,NULL,2000), ('l2','late','dcf',2,NULL,900), ('l3','pulled','dcf',2,500,2000);
  INSERT INTO template_releases VALUES ('dcf',1,'k1'), ('dcf',2,'k2');
`);
const status = async (orgId) => {
  const env = {
    DB,
    FILES: { get: async () => ({ body: 'zip', size: 3 }) },
    whoIs: async () => ({ orgId, userId: 'u' }),
    now: () => 1000,
  };
  return (await downloadTemplate(new Request('https://market.example.com/templates/dcf/download'), env)).status;
};

test('a current license downloads', async () => assert.equal(await status('ok'), 200));
test('an expired license does not', async () => assert.equal(await status('late'), 402));
test('a revoked license does not', async () => assert.equal(await status('pulled'), 402));
