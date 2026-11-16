#!/bin/sh
# Stands in for the MCP service until it is built: keeps the session (and so the display stack and noVNC) running.
# The service replaces this CMD; it launches Chrome itself as its child, with the image's flags
# ($DOUYIN4U_CHROME_FLAGS_FILE), --user-data-dir=$DOUYIN4U_PROFILE_DIR and --remote-debugging-port=$DOUYIN4U_CDP_PORT.
echo "douyin4u-service: placeholder; the MCP service is not built yet. Chrome is not started." >&2
exec sleep infinity
