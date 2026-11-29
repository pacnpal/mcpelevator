// Offline GraphQL boundary for the pinned upstream CLI and its stock stdio peer.
globalThis.fetch = async (_url, options) => {
  const {query, variables} = JSON.parse(options.body);
  const user = {id: 42, username: 'fixture-owner'};
  const session = {user, accessToken: 'synthetic-access'};
  let data;
  if (query.includes('mutation Login(') && variables.username === user.username) {
    data = {login: {...session, refreshToken: {id: 17, token: 'synthetic-refresh'}}};
  } else if (query.includes('mutation RefreshToken(') && variables.token === 'synthetic-refresh') {
    data = {refreshToken: session};
  } else if (query.includes('query Wishlists(') && variables.username === user.username
             && options.headers.authorization === 'Bearer synthetic-access') {
    data = {wishlists: [{id: 83, name: 'Synthetic owner list'}]};
  } else if (query.includes('mutation Logout(')) {
    data = {logout: true};
  } else {
    throw new Error('Unexpected synthetic request');
  }
  return Response.json({data});
};
