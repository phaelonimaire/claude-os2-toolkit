# OS/2 TCP/IP Services - boot chain, configuration files, daemons, inetd, user access

How IBM's TCP/IP for OS/2 (the MPTS 6.01 stack shipped with Warp Server for e-Business; the daemon binaries carry
the build tag `TCP/IP 4.3` [OBS-RE]) brings its network and services up, which file controls what, who reads and
who writes each file, how the daemons start and authenticate, and what the Java configuration notebook (TCPCFG2)
rewrites when it saves. For a session asked to change how IBM's services are configured or started. The stack's
drivers, CNTRL and INETWAIT internals are in `tcpip-stack.md`; the sockets API in `tcpip-sockets.md`.

**Provenance.** Tags as defined in `README.md`. IBM's books cited by title and topic: the TCP/IP **Guide** and
**Command Reference** (`TCPGUIDE.HLP`, `TCPCR.HLP` in `\TCPIP\HELP`), the **MPTS Configuration Guide**, the **DHCP
Client** book, the DHCP Client Monitor help (`DHCMMST.HLP` in `\MPTN`), the OS/2 **Command Reference** (CMDREF).
[OBS-RE] claims come from strings, LX import/export tables and disassembly of the binaries named, and from
decompiling the notebook's `tcpcfg2.jar`. [OBS] claims are measurements on a Warp Server for e-Business system: one
run of the notebook's own data classes (load, edit, save through IBM's code, no GUI) with the files captured before
and after, and logins against hand-written user files. Paths are the default install (`C:\MPTN`, `C:\TCPIP`, `%ETC%`
= `C:\MPTN\ETC`).

---

## 1. The boot chain

```
CONFIG.SYS   DEVICE=  NDIS (PROTMAN, MAC), SOCKETSK.SYS, AFOS2.SYS, AFINETK.SYS, VDOSTCP.VDD ...
             CALL=NETBIND.EXE, RUN=LANMSGEX.EXE, RUN=CNTRL.EXE
             CALL=CMD.EXE /Q /C MPTSTART.CMD >NUL
                 INETWAIT 1>NUL ; IF ERRORLEVEL 1 GOTO END
                 CALL SETUP.CMD    route -fh / arp -f / ifconfig lo / ifconfig lanN | dhcpstrt -i lanN /
                                   [ipgate] / [route add ...]
                 [CALL NBSETUP.CMD]
WPS          Startup folder object "TCP/IP Startup" <TCP/IP50>, minimized -> TCPSTART.CMD
                 [CALL B4TCP.CMD] ; TOGGLE.EXE ; IF ERRORLEVEL 1 GOTO :DONESERVERS
                 start | start /min | detach <daemon> <params>   (inetd among them)
                 [CALL TCPEXIT.CMD]
```

- **Interfaces at CONFIG.SYS time, daemons after the desktop.** MPTSTART.CMD runs before PM with its output sent
  to NUL [OBS-RE: the installed CONFIG.SYS and MPTSTART.CMD]. TCPSTART.CMD is run by a WPProgram object in the
  Startup folder (`EXENAME=TCPSTART.CMD;MINIMIZED=YES`; `IFOLDER.EXE` creates it from `\TCPIP\BIN\DSKBASE.TCP`, from an install
  step not identified) [OBS-RE]. Startup-folder objects run whenever the WPS starts, not only at boot, unless
  `SET RESTARTOBJECTS=REBOOTONLY` [DOC-IBM - CMDREF "RESTARTOBJECTS"]; so every WPS restart runs TCPSTART.CMD again
  [INF].
- **INETWAIT can silently skip all of SETUP.CMD.** The installed MPTSTART.CMD jumps to its end when INETWAIT fails
  (it waits for the NDIS bindings, not for an address - `tcpip-stack.md`). Then there is no loopback, no address, no
  DHCP and no routes, and nothing is reported [OBS-RE].
- **Nothing waits for a daemon, and nothing orders daemons after DHCP.** `start` and `detach` launch a new session or
  a detached process and return [DOC-IBM - CMDREF "DETACH", "START"; INF]; TCPSTART.CMD has no checks [OBS-RE].
- **The hooks.** `B4TCP.CMD` and `TCPEXIT.CMD` in `\TCPIP\BIN` are called if they exist. A byte search of an
  installed system finds them only in TCPSTART.CMD and its copies: no IBM component creates or documents them; they
  are user hooks [OBS-RE]. Searched IBM's books for B4TCP, TCPEXIT and TOGGLE: absent.
- **TOGGLE.EXE** is the LAN half of the dial-up switch. It finds `SETUP.CMD` on PATH; if a line contains
  `ifconfig lan` and no `rem` (a static LAN interface) it writes `%ETC%\TCPOS2.INI` app `CONNECTION` key
  `CURRENT_CONNECTION` = `LAN`, deletes `%ETC%\resolv` when `resolv2` exists, and copies `resolv2` to the DOS
  stack's `\TCPIP\DOS\ETC\resolv`. Its `main` always returns 0, so the `IF ERRORLEVEL 1` skip of every daemon fires
  only if TOGGLE cannot run at all [OBS-RE: disassembly; the last point INF].

### 1.1 DHCP

- `dhcpstrt [-d maxwait] [-i lanN]` starts `dhcpcd.exe -i lanN` detached (`DosExecPgm`, `EXEC_BACKGROUND`), then
  polls for the event semaphore `\SEM32\dhcprdy` every 5 s and waits on it [OBS-RE]. No IBM book has a command page
  for DHCPSTRT; it appears only in an example SETUP.CMD [DOC-IBM - MPTS Service Guide].
- **The default wait is 60 s.** Its usage text says 45 s; the code initialises it to 60, and runs print "maximum
  wait = 60 seconds" [OBS-RE, OBS]. Any value is rounded up to a multiple of 5.
- **Exit codes:** 0 = semaphore posted in time (also `-d 0`, and the usage path); 1 = dhcpcd never created the
  semaphore, or the wait ran out ("Continuing to try in background" - dhcpcd stays resident and keeps trying);
  -1 = DosExecPgm failed [OBS-RE].
- dhcpcd creates `\SEM32\dhcprdy` at start-up and posts it right after it sets the leased address; it installs the
  address, mask and default route itself. Configuration `%ETC%\dhcpcd.cfg`, lease `%ETC%\dhcpc.db` [OBS-RE;
  DOC-IBM - DHCP Client book].
- **A second dhcpcd exits silently**: its semaphore create fails, and DHCPSTRT then opens the first instance's
  already-posted semaphore and reports success [OBS-RE].
- DDNS is dhcpcd running the `updateDNS` command (nsupdate) on every lease grant and renewal [DOC-IBM - DHCP Client
  book]; the notebook adds a "DDNS Configuration" object to the Startup folder when DDNS is turned on [OBS-RE].

## 2. Files: who reads, who writes

"Notebook" is TCPCFG2. Every file it writes goes through IBM's OOCS configuration engine (`TCPOOCS.DLL`), using a
rule file in `%ETC%\DAT\` (`TOXSETUP.DAT` for setup.cmd, `TOXTCPST.DAT` for tcpstart.cmd, and so on) and text
writers in `TCPOOCSX.DLL`; it regenerates the file from its keyword model rather than editing it in place [OBS-RE].

| File | Read by | Written by | Format documented |
|---|---|---|---|
| `CONFIG.SYS` | boot | notebook: only `SET HOSTNAME`, `USE_HOSTS_FIRST`, `LPR_SERVER`, `LPR_PRINTER`, `TZ`, `USER`; MPTS: the driver lines | yes |
| `\MPTN\BIN\SETUP.CMD` | MPTSTART | notebook (network, routing pages); MPTS | the commands, in the Command Reference |
| `%ETC%\dhcpcd.cfg` | dhcpcd | notebook (DHCP, DDNS); DDNSCFG | DHCP Client book |
| `\TCPIP\BIN\TCPSTART.CMD` | Startup-folder object | notebook (Autostart) | no |
| `%ETC%\inetd.lst` | inetd | notebook (Autostart, INETD services) | Guide "Setting Up the Environment"; MPTS Configuration Guide optional-files table |
| `%ETC%\services` | daemons, via `getservbyname` | nobody | - |
| `%ETC%\resolv2`, `hosts` | resolver | notebook (Host Names) | MPTS Configuration Guide |
| `%ETC%\tcpnbk.lst` | `CFG2API.DLL` for ftpd, rexecd, telnetdc | notebook (User Access) | only a commented sample, `\TCPIP\SAMPLES\ETC\tcpnbk.lst` |
| `%ETC%\rhosts` | rshd | notebook (RSHD) | Guide |
| `%ETC%\tftpauth`, `tftpacc.ctl` | tftpd | notebook (TFTPD pages) | Guide "TFTP Authorization File", "The tftpacc.ctl file" |
| `%ETC%\socks.env`, `socks.cfg` | SOCKS clients | notebook (SOCKS); passwords in plain text | no |
| `%ETC%\exports` | NFS server | notebook (plain Java file I/O, not OOCS) | NFS book |
| `%ETC%\HOSTS.LPD`, `syslog.cnf`, `sendmail.cf`, `gateways` | lpd, syslogd, sendmail, routed | by hand | the shipped files' comments; Guide; MPTS Configuration Guide |
| `%ETC%\adminpw.pub`, `adminpw.pvt` | the remote-configuration server `tcpcfg2d` | notebook | no (a DSA key pair) |
| OS2SYS.INI `LPRPDRVR`/`MAXPORTS`, spooler ports `\PIPE\LPDn` | lprportd, the LPR port driver | notebook (Printing), on every CONFIG.SYS save | no |
| `*.nbk` beside each file | nobody | notebook, on every load | a pre-edit snapshot |
| `*.tcp`, `*.MPT` | nobody | installer / MPTS | pristine / previous copies |

[OBS-RE for the notebook's readers and writers; DOC-IBM where a format is marked documented.]

**Environment.** All set in CONFIG.SYS, so a change reaches boot- and WPS-started programs only after a reboot:
`ETC` (every file above), `HOSTNAME`, `USE_HOSTS_FIRST` (the notebook treats the line's presence as on, even `=0`
[OBS-RE]), `TZ`, `USER`, `LPR_PRINTER`/`LPR_SERVER`, `REXECDTIME`/`RSHDTIME`, `COMSPEC` (inetd and telnetd use it)
[DOC-IBM - Guide; OBS-RE].

## 3. Daemons

None is a PM program: all are windowed VIO programs except TELNETDC (full screen); INETD, TELNETD and TELNETDC are
16-bit [OBS-RE: module flags].

| Daemon | Started by | Reads | Access control |
|---|---|---|---|
| inetd | tcpstart (`start`; detached breaks telnetd) | inetd.lst, services | none |
| ftpd | tcpstart only - INETD refuses ftp | tcpnbk.lst via CFG2API | CFG2API `userValid`, `getTrusers`, `getHomeDir` |
| telnetd -> telnetdc | tcpstart `start` (detach not offered), or inetd | tcpnbk.lst via CFG2API; `telnetd.cmd` or the user's shell | CFG2API `USERVALID16`, `GETSHELL16` |
| rexecd | tcpstart or inetd | tcpnbk.lst via CFG2API; `REXECDTIME` | CFG2API `userValid` |
| rshd | tcpstart or inetd | rhosts; `RSHDTIME` | `host [user]` by resolved name; no password |
| lpd | tcpstart or inetd | HOSTS.LPD, the spooler queues | HOSTS.LPD allow/deny |
| tftpd | tcpstart only - INETD refuses tftp | tftpauth (with `-s`), tftpacc.ctl | per-host directories, allow/deny paths; no users |
| routed, sendmail, syslogd, portmap, talkd, rsvpd, timed, lprportd | tcpstart | gateways / sendmail.cf / syslog.cnf / ... | - |

[OBS-RE: import tables and strings; INETD contains "inetd does not support ftp service" and "... tftp service".
DOC-IBM - Guide, Command Reference for flags and files.]

**inetd.** One line per server, `service protocol server`; no comments or blank lines, or INETD does not start; the
servers it starts take **no parameters** - `REXECDTIME` and `RSHDTIME` in CONFIG.SYS are the only settings they get
[DOC-IBM - Guide "Setting Up the Environment"]. INETD accepts, then starts `<COMSPEC> /c <server> <socket#>`; the
server adopts the socket [OBS-RE]. Do not start a server both from tcpstart and inetd [DOC-IBM - Guide].

## 4. No daemon management

**IBM provides no means of stopping, restarting or supervising a TCP/IP daemon.** A daemon is started by inetd, by
`detach`, or by `start`/`start /min` in a windowed session; after that nothing manages it. The only documented stop
is Window List -> Close for a windowed server [DOC-IBM - Guide "Stopping a TCP/IP for OS/2 Server"]; a detached one
is not in the Window List and has nothing. INETD has no stop option [DOC-IBM - Command Reference "inetd"]. The
stack's drivers load only at boot. Searched the Guide, Command Reference and MPTS Configuration Guide for any other
way: absent.

The one exception is dhcpcd. `dhcpmon` (the PM DHCP Client Monitor) also has an undocumented command mode: `-r`
renew, `-l` release, `-t` terminate, `-v` verbose, `-q<name>` another queue; each opens `\QUEUES\DHCPCQUE`, writes
the request code (2Ch, 2Dh, 2Eh) with no data, and closes it; command mode always exits 0. The GUI's Release Lease
and Request Lease use the same requests [OBS-RE; DOC-IBM - DHCMMST "Request Lease"]. `dhcpmon -t` ends dhcpcd
[OBS: after it, a new dhcpstrt ran a full first lease].

**Re-running scripts is not a restart.** Re-running SETUP.CMD (or `mptstart`) flushes every route - `route -fh` -
including the default route dhcpcd installed, and its `dhcpstrt` cannot repair that (the second dhcpcd exits, see
section 1.1) [DOC-IBM - Command Reference "flush"; OBS-RE]. Re-running TCPSTART.CMD starts a second copy of every
enabled daemon [INF].

## 5. Users and passwords

`%ETC%\tcpnbk.lst` holds one block per user. The notebook writes it like this [OBS]:

```
SRVRUSR=(
     USERID=probe
     password=00CAFD126182E8A9E7C01BB2F0DFD00496BE724F
     comment=probe user
     uid=
     gid=
     shell= telnetd.cmd
     homedir=D:\probe
     FTPD=(
          active=1
          read=D:\probe
          canread=0
          write=D:\probe\in
          canwrite=0
          log=
          idletimeout=600
     )
     TELNETD=(
          active=1
     )
     rexecd=(
          active=1
     )
     nfsd=(
          active=0
     )
)
```

- `password` is the hex SHA-1 of the plaintext, unsalted; the notebook writes it upper case, and the daemons also
  accept lower case [OBS]. No password is `password=` (empty).
- The service's `active = 1` is required; the file is re-read on every login, so no daemon restart is needed; a
  hand-written file is accepted [OBS]. IBM says security settings can only be changed with the notebook [DOC-IBM -
  Guide "Ensuring Network Security"]; that is the intended path, not a lock.
- `canread`/`canwrite = 0` turn the `read`/`write` lists into deny lists. **`anonymous` with `canwrite = 0` and no
  `write` list can write anywhere** [OBS]. `anonymous` accepts any password [DOC-IBM - Guide "FTP Access"; OBS].
- `SET CFG2DEB=1` in a daemon's environment makes CFG2API write `%ETC%\CFG2API.LOG`, including both hashes
  [OBS-RE]. CFG2API imports PMWIN, PMWP and PMSHAPI, so ftpd, rexecd and telnetdc need those DLLs loadable even when
  detached [OBS-RE].
- `trusers` is no longer used [DOC-IBM - Guide]; the name survives as the CFG2API call that returns tcpnbk.lst's FTP
  lists [OBS-RE].

## 6. What a notebook save does

Measured by driving the notebook's data classes and capturing every file before and after [OBS]:

- **Hand-added lines survive** in SETUP.CMD (kept in place) and TCPSTART.CMD.
- **A first save rewrites SETUP.CMD anyway:** every `REM ifconfig lanN` gains ` metric 1 mtu 1500` and `ipgate off`
  is appended. A stock SETUP.CMD has no `ipgate` line, so its absence means the notebook has never saved it.
- **Start modes in TCPSTART.CMD:** `REM start x p` = off; `start x p`, `start /min x p`, `detach x p`. An INETD
  service keeps `REM start <svc> <params>` there (parameters stored, unused) and gets `<service> <proto> <server>` in
  inetd.lst, with the parameters dropped; services of the other types get no inetd.lst line.
- rhosts gets ` host.domain user`; tftpauth gets ` <dir> RO  <host> <host>`.
- Load, save, load, save gives byte-identical files.

Known notebook defects, read from its code [OBS-RE]: the "-allrs" and "-icmpred" boxes write the default token, so
neither option can be produced; dhcpcd.cfg has one unkeyed interface block, so only one interface can use DHCP;
"use previous DHCP configuration" always reloads checked (a `!=` string comparison); editing only a route's metric or
mask is not saved; the NFS "public" flag is never read back; the TFTP read-only test compares a translated label
with `"R/O"`, so it works only in English.

## 7. Verify

- The boot chain: read `\MPTN\BIN\MPTSTART.CMD`, `SETUP.CMD` and `\TCPIP\BIN\TCPSTART.CMD` on an installed system.
- inetd refusing ftp/tftp: `strings INETD.EXE | grep 'does not support'`.
- Which daemons use CFG2API: the import tables of FTPD.EXE, REXECD.EXE, TELNETDC.EXE (any LX/NE dumper).
- The SHA-1: `printf '%s' 'secret1' | sha1sum` gives the value in section 5.

**The tell.** A configuration that "comes back" after a reboot, a daemon that is not running though tcpstart lists
it, or a DHCP address that vanished after someone re-ran SETUP.CMD: look at which file the notebook regenerated,
whether INETWAIT timed out, and whether the daemon was started detached - nothing will have told you.
