const mcpRoute = /\/[sg]\/[a-z0-9-]+\/mcp$/;
// This client uses a single exchange, even if the gateway report used a handshake revision.
const discoveryRevision = '2026-07-28';
const discoveryMethod = 'server/discover';
const discoveryRequest = JSON.stringify({
	jsonrpc: '2.0',
	id: 1,
	method: discoveryMethod,
	params: {
		_meta: {
			'io.modelcontextprotocol/protocolVersion': discoveryRevision,
			'io.modelcontextprotocol/clientCapabilities': {}
		}
	}
});

export function clientCheckCommand(advertisedEndpoint: string, route: string): string | null {
	let endpoint: URL;
	try {
		endpoint = new URL(advertisedEndpoint, window.location.origin);
	} catch {
		return null;
	}
	if (!['http:', 'https:'].includes(endpoint.protocol)) return null;
	if (route.match(mcpRoute)?.[0] !== route || !mcpRoute.test(endpoint.pathname)) return null;
	// Keep the advertised base, including any reverse proxy path prefix. The report
	// supplies the checked route. Omit URL user info, query parameters and fragments.
	const url = endpoint.origin + endpoint.pathname.replace(mcpRoute, route);
	const quotedUrl = `'${url.replaceAll("'", "'\\''")}'`;
	return `(
endpoint=${quotedUrl}
printf 'Endpoint: %s\\nClient credential: untested\\n' "$endpoint"
if status=$(curl -q --silent --globoff --max-time 12 --output /dev/null --write-out '%{http_code}' \\
  --header 'Accept: application/json, text/event-stream' \\
  --header 'Content-Type: application/json' \\
  --header 'Mcp-Protocol-Version: ${discoveryRevision}' \\
  --header 'Mcp-Method: ${discoveryMethod}' \\
  --data '${discoveryRequest}' --url "$endpoint"); then
  printf 'Result: HTTP %s\\n' "$status"
  case "$status" in
    401|403) next='Verify route access using the credential in your MCP client.' ;;
    400|406|415|422) next='Check whether the endpoint supports sessionless MCP ${discoveryRevision} discovery.' ;;
    404|405) next='Verify the endpoint URL, MCP HTTP exposure, and discovery support.' ;;
    502|503|504) next='Check the gateway and Server activation, then retry.' ;;
    3??) next='Check the advertised endpoint URL and reverse proxy redirects.' ;;
    *) next='Open your MCP client to check protocol discovery and authentication.' ;;
  esac
else
  printf 'Result: HTTP check did not complete (curl exit %s)\\n' "$?"
  next='Check the endpoint address, network and TLS from this device.'
fi
printf 'Next action: %s\\n' "$next"
)`;
}
