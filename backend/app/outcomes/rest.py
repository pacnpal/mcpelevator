"""Observe the bridge's REST envelope within the proxy's existing stream budget."""

from app.outcomes import direct


class RestObservation(direct.Observation):
    route = "rest"

    def observe(self, data, status):
        if status != 200:
            return
        reply = direct._json(data)
        if (isinstance(reply, dict) and type(reply.get("is_error")) is bool
                and isinstance(reply.get("content"), list)):
            self.reply("tool_error" if reply["is_error"] else "complete")
