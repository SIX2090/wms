"""Private startup files. No permission change or write during application import."""
import os
import re
import stat


def _restricted_dacl(sddl):
    """Reject ambiguous grants. OW is the owner, SY local system, BA local administrators."""
    match = re.fullmatch(r'O:([^:()]+?)D:[PAI]*((?:\([^()]+\))+)', sddl)
    if not match:
        return False
    owner, entries = match.groups()
    allowed = {'SY', 'BA', 'OW'}
    if owner in {'SY', 'BA'} or re.fullmatch(r'S-1-5-21-(?:\d+-){3}\d+', owner):
        allowed.add(owner)
    else:
        return False
    for ace in re.findall(r'\(([^)]+)\)', entries):
        fields = ace.split(';')
        if len(fields) != 6 or fields[0] != 'A' or fields[-1] not in allowed:
            return False
    return True


def _windows_descriptor(path, create):
    """Create with a protected DACL or open existing metadata without changing its ACL."""
    import ctypes as c
    import msvcrt
    from ctypes import wintypes as w

    class Attributes(c.Structure):
        _fields_ = [('length', w.DWORD), ('descriptor', c.c_void_p), ('inherit', w.BOOL)]

    kernel = c.WinDLL('kernel32', use_last_error=True)
    security = c.WinDLL('advapi32', use_last_error=True)
    descriptor = c.c_void_p()
    kernel.LocalFree.argtypes = [c.c_void_p]
    kernel.LocalFree.restype = c.c_void_p
    kernel.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, c.POINTER(Attributes),
                                   w.DWORD, w.DWORD, w.HANDLE]
    kernel.CreateFileW.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    attrs = None
    if create:
        convert = security.ConvertStringSecurityDescriptorToSecurityDescriptorW
        convert.argtypes = [w.LPCWSTR, w.DWORD, c.POINTER(c.c_void_p), c.c_void_p]
        if not convert('D:P(A;;FA;;;OW)(A;;FA;;;SY)(A;;FA;;;BA)', 1, c.byref(descriptor), None):
            raise c.WinError(c.get_last_error())
        attrs = Attributes(c.sizeof(Attributes), descriptor, False)
    try:
        # CREATE_NEW / OPEN_EXISTING, READ_CONTROL, FILE_FLAG_OPEN_REPARSE_POINT.
        handle = kernel.CreateFileW(str(path), 0x40020000 if create else 0x80020000,
                                    0 if create else 1, attrs, 1 if create else 3, 0x00200000, None)
        if handle == w.HANDLE(-1).value:
            raise c.WinError(c.get_last_error())
    finally:
        if descriptor.value:
            kernel.LocalFree(descriptor)
    try:
        return msvcrt.open_osfhandle(handle, os.O_BINARY | (os.O_WRONLY if create else os.O_RDONLY))
    except OSError:
        kernel.CloseHandle(handle)
        raise


def _check_windows_acl(fd):
    """Inspect the open handle. Windows chmod does not limit other users' read access."""
    import ctypes as c
    import msvcrt
    from ctypes import wintypes as w

    security = c.WinDLL('advapi32', use_last_error=True)
    free = c.WinDLL('kernel32').LocalFree
    free.argtypes = [c.c_void_p]
    free.restype = c.c_void_p
    info = security.GetSecurityInfo
    info.argtypes = [w.HANDLE, w.DWORD, w.DWORD] + [c.c_void_p] * 5
    info.restype = w.DWORD
    convert = security.ConvertSecurityDescriptorToStringSecurityDescriptorW
    convert.argtypes = [c.c_void_p, w.DWORD, w.DWORD, c.POINTER(w.LPWSTR), c.c_void_p]
    descriptor, owner, acl = c.c_void_p(), c.c_void_p(), c.c_void_p()
    text = w.LPWSTR()
    # SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
    error = info(msvcrt.get_osfhandle(fd), 1, 5, c.byref(owner), None, c.byref(acl), None, c.byref(descriptor))
    if error:
        raise c.WinError(error)
    try:
        if not acl.value or not convert(descriptor, 1, 5, c.byref(text), None):
            raise PermissionError('Cannot verify DACL')
        if not _restricted_dacl(text.value):
            raise PermissionError('Review Windows ACL')
    finally:
        if text:
            free(text)
        free(descriptor)


def _open_private(path, create):
    if os.name == 'nt':
        return _windows_descriptor(path, create)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL if create else os.O_RDONLY
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)


def _protect(fd):
    metadata = os.fstat(fd)
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1
            or getattr(metadata, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise PermissionError('Not a private regular file')
    if os.name == 'nt':
        _check_windows_acl(fd)
    else:
        if metadata.st_uid != os.geteuid():
            raise PermissionError('Unexpected file owner')
        os.chmod(fd, 0o600)
        if stat.S_IMODE(os.fstat(fd).st_mode) != 0o600:
            raise PermissionError('Private mode unavailable')


def _private_file(path, value=None):
    """Check the owner and permissions before writing any bytes. Never truncate a competing file."""
    create = value is not None
    fd = _open_private(path, create)
    created = None
    try:
        try:
            if create:
                created = os.fstat(fd)
            _protect(fd)
            if create:
                with os.fdopen(fd, 'wb', closefd=False) as stream:
                    stream.write(value.encode('utf-8'))
                    stream.flush()
                    os.fsync(fd)
        finally:
            os.close(fd)
        if create and not os.path.samestat(created, os.lstat(path)):
            raise PermissionError('Startup file changed')
    except OSError:
        if created is not None and os.path.samestat(created, os.lstat(path)):
            os.unlink(path)
        raise
