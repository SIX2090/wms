"""物料远程图片的地址检查。"""
import ipaddress
import socket


def _is_private_or_loopback_host(hostname):
    """检查主机名是否指向内网/回环/私有地址，用于阻止 SSRF。

    解析 hostname 的所有 A/AAAA 记录，只要有一个落在私有/回环/链路本地/
    保留地址段即判定为内网地址。
    """
    try:
        infos = socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        # DNS 解析失败：保守拒绝，避免攻击者用不存在的域名绕过校验
        return True
    for info in infos:
        ip_str = info[4][0]
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            return True
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return True
    return False
