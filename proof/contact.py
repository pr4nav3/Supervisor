"""The control: looks up the server the library names in its source and opens one TLS connection. Sends no data."""
import socket, ssl, sys
host = "mobile.events.data.microsoft.com"
context = ssl.create_default_context(); context.check_hostname = False; context.verify_mode = ssl.CERT_NONE
with context.wrap_socket(socket.create_connection((host, 443), 15), server_hostname=host) as s:
    print(s.version())
