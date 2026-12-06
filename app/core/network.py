from ipaddress import ip_address

from starlette.requests import Request


def client_ip(request: Request, header_name: str) -> str | None:
    if header_name:
        forwarded = request.headers.get(header_name, "").strip()
        if _is_ip(forwarded):
            return forwarded
    if request.client and _is_ip(request.client.host):
        return request.client.host
    return None


def _is_ip(value: str) -> bool:
    try:
        ip_address(value)
    except ValueError:
        return False
    return True
