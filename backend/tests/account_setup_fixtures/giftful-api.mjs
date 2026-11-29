// Offline GraphQL boundary for the pinned upstream CLI and its stock stdio peer.
import { appendFileSync, existsSync } from 'node:fs';

globalThis.fetch = async (_url, options) => {
  const {query, variables} = JSON.parse(options.body);
  if (process.env.FIXTURE_REQUEST_LOG) {
    appendFileSync(process.env.FIXTURE_REQUEST_LOG, query.match(/(?:query|mutation) (\w+)/)?.[1] + '\n');
  }
  if (process.env.FIXTURE_OFFLINE || (process.env.FIXTURE_OFFLINE_FILE && existsSync(process.env.FIXTURE_OFFLINE_FILE))) {
    throw new Error('Synthetic upstream offline');
  }
  const second = process.env.FIXTURE_OWNER === 'second';
  const user = second ? {id: 43, username: 'fixture-second'} : {id: 42, username: 'fixture-owner'};
  const refreshToken = second ? 'synthetic-second-refresh' : 'synthetic-refresh';
  const accessToken = second ? 'synthetic-second-access' : 'synthetic-access';
  const session = {user, accessToken};
  let data;
  if (query.includes('mutation Login(') && variables.username === user.username) {
    data = {login: {...session, refreshToken: {id: 17, token: refreshToken}}};
  } else if (query.includes('mutation RefreshToken(') && variables.token === refreshToken) {
    data = {refreshToken: session};
  } else if (query.includes('query Wishlists(') && variables.username === user.username
             && options.headers.authorization === 'Bearer ' + accessToken) {
    data = {wishlists: second
      ? [{id: 84, name: 'Synthetic second owner list'}]
      : [{id: 83, name: 'Synthetic owner list'}]};
  } else if (query.includes('mutation Logout(')) {
    data = {logout: true};
  } else {
    throw new Error('Unexpected synthetic request');
  }
  return Response.json({data});
};
