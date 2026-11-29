"""Счётчики трафика сетевых адаптеров Windows (GetIfEntry2) — весь трафик адаптера, включая Steam."""
import ctypes
from ctypes import wintypes

ULONG64 = ctypes.c_uint64


class GUID(ctypes.Structure):
    _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD), ("d3", wintypes.WORD), ("d4", ctypes.c_ubyte * 8)]


class MIB_IF_ROW2(ctypes.Structure):
    _fields_ = [
        ("InterfaceLuid", ULONG64),
        ("InterfaceIndex", wintypes.ULONG),
        ("InterfaceGuid", GUID),
        ("Alias", wintypes.WCHAR * 257),
        ("Description", wintypes.WCHAR * 257),
        ("PhysicalAddressLength", wintypes.ULONG),
        ("PhysicalAddress", ctypes.c_ubyte * 32),
        ("PermanentPhysicalAddress", ctypes.c_ubyte * 32),
        ("Mtu", wintypes.ULONG),
        ("Type", wintypes.ULONG),
        ("TunnelType", ctypes.c_int),
        ("MediaType", ctypes.c_int),
        ("PhysicalMediumType", ctypes.c_int),
        ("AccessType", ctypes.c_int),
        ("DirectionType", ctypes.c_int),
        ("InterfaceAndOperStatusFlags", ctypes.c_ubyte),
        ("OperStatus", ctypes.c_int),
        ("AdminStatus", ctypes.c_int),
        ("MediaConnectState", ctypes.c_int),
        ("NetworkGuid", GUID),
        ("ConnectionType", ctypes.c_int),
        ("TransmitLinkSpeed", ULONG64),
        ("ReceiveLinkSpeed", ULONG64),
        ("InOctets", ULONG64),
        ("InUcastPkts", ULONG64),
        ("InNUcastPkts", ULONG64),
        ("InDiscards", ULONG64),
        ("InErrors", ULONG64),
        ("InUnknownProtos", ULONG64),
        ("InUcastOctets", ULONG64),
        ("InMulticastOctets", ULONG64),
        ("InBroadcastOctets", ULONG64),
        ("OutOctets", ULONG64),
        ("OutUcastPkts", ULONG64),
        ("OutNUcastPkts", ULONG64),
        ("OutDiscards", ULONG64),
        ("OutErrors", ULONG64),
        ("OutUcastOctets", ULONG64),
        ("OutMulticastOctets", ULONG64),
        ("OutBroadcastOctets", ULONG64),
        ("OutQLen", ULONG64),
    ]


_GetIfEntry2 = ctypes.WinDLL("iphlpapi").GetIfEntry2
_GetIfEntry2.argtypes = [ctypes.POINTER(MIB_IF_ROW2)]


def read_counters(indexes):
    """{index: (принято_байт, отправлено_байт)} для заданных индексов интерфейсов."""
    out = {}
    for i in indexes:
        row = MIB_IF_ROW2()
        row.InterfaceIndex = i
        if _GetIfEntry2(ctypes.byref(row)) == 0:
            out[i] = (row.InOctets, row.OutOctets)
    return out
