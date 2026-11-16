# encoding:utf-8

"""douyin4u's MCP service: the contract of ``spec/contracts/douyin-mcp.md``.

Installed with the ``[mcp]`` extra. The library (everything outside this
package) never imports it: the service reaches the page only through the
narrow protocol in ``port.py``, and nothing here imports Playwright, so the
page thread stays the only code that touches the browser.
"""
