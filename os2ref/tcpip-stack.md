# OS/2 TCP/IP Stack Internals - the MPTS drivers, INET$, the gate and CNTRL

How IBM's 32-bit TCP/IP stack (MPTS 6.01 / TCP/IP 5.0, as shipped with Warp Server for e-Business and
Warp 4 FixPak 13 and later) is built underneath the sockets API: the three protocol drivers and the
devices they expose, the order in which they come up, the far-call gate `TCPIP32.DLL` uses, the
`DosDevIOCtl` and ring-0 paths into the same code, and the observable rules of `socket()`, ioctl,
socket options, sysctl and the routing socket as the drivers answer them. It is the internals
companion to `tcpip-sockets.md`, which holds the application API (prototypes, constants, structures);
those are linked, not repeated. Driver ABIs (headers, request packets, Strategy commands, DevHlp) are
in `drivers.md` and `driver-lifecycle.md`.

**Build.** Read from the MPTS 6.01 binaries `SOCKETSK.SYS`, `AFINETK.SYS`, `AFOS2.SYS` (all LX, no
`.sym`), `CNTRL.EXE`, `TCPIP32.DLL`, `INETWAIT.EXE` and `TCPBEUI.OS2`. Offsets quoted are facts about
that one build; what carries over is the sequence, the function numbers and the answers. The 16-bit
`SOCKETS.SYS`/`AFINET.SYS` pair is the older twin and is not covered.

**Provenance.** Tags as defined in `README.md`. RE write-ups behind [OBS-RE] claims are unpublished
notes; [OBS] claims are measurements on a Warp Server for e-Business clone (14.104a SMP retail kernel,
the binaries above, one NIC) with small probe programs calling `TCPIP32.DLL` by ordinal or through a
raw gate fetched as `TCPIP32` fetches it. Toolkit headers are cited from the Warp 4.5 Toolkit `H/`
directory, wherever you unpacked it. The three call paths and the gate's numbering are in IBM's
`H/genio.h` [DOC-IBM]; IBM documents **no** per-call argument block layout, result/error slot, or
status convention for them (searched: the Toolkit `H/` headers, `LIB/tcpip32.lib`,
`SAMPLES/TCPIPTK/R0LIB32`, `tcppr`) - those are RE-only.

**Byte-order and numbering notes.** Function numbers are hex (`62h`); a request-packet status is the
16-bit word the Strategy routine stores (`0100h` DONE, `8103h` error + unknown command, `810Ch` error +
general failure). Through `DosDevIOCtl` a status `8103h` reaches the caller as rc 22
(ERROR_BAD_COMMAND) and `810Ch` as rc 31 (ERROR_GEN_FAILURE). Socket errors are BSD numbers; the
`SOCE*` value a program sees is BSD + 10000 (`tcpip-sockets.md` section 10).

---

## 1. The drivers, their devices and headers

A standard install loads exactly three stack drivers, in this order, then starts `CNTRL.EXE`
[OBS-RE: the install's CONFIG.SYS; `LANTRAN.LOG`]:

```
DEVICE=C:\MPTN\PROTOCOL\SOCKETSK.SYS
DEVICE=C:\MPTN\PROTOCOL\AFOS2.SYS
DEVICE=C:\MPTN\PROTOCOL\AFINETK.SYS
DEVICE=C:\MPTN\PROTOCOL\VDOSTCP.VDD     (a VDD, later)
...
RUN=C:\MPTN\BIN\CNTRL.EXE
```

`AFNB.SYS` (AF_NB, device `MPTN_NB$`), `FWIP`, `IPSEC`, `DES`, `MD5` and `CDMF` ship in
`MPTN\PROTOCOL` but a standard install does not load them [OBS-RE].

| driver | role | devices | header attr | IDC | caps |
|---|---|---|---|---|---|
| `SOCKETSK.SYS` | the socket layer: socket table, select, SOL_SOCKET options, the gate, mbufs, the domain registry | `INET$` (first header), `IFNET$` (second) | `C880h` each | both headers share one IDC entry | (level 1, none) |
| `AFINETK.SYS` | address families AF_INET (2) and PF_ROUTE (39): IP, ICMP, IGMP, UDP, TCP, raw, routing, ARP, the interfaces | `AFINET$` | `C980h` | own IDC word | `10h` |
| `AFOS2.SYS` | address family AF_OS2 = AF_UNIX = AF_LOCAL (1), domain "lipc" | `AFOS2$` | `C980h` | own IDC word | `10h` |

[OBS-RE: each driver's object 1 headers]. `C880h` = character + IDC + DEV_30 + level 1; `C980h` = the
same at level 3, with capabilities `10h` = INIT_COMPLETE only. **All four headers have DEV_30**, so
`DosOpen`/`DosClose` send them OPEN (0Dh) and CLOSE (0Eh); all four answer DONE and do nothing
[OBS-RE]. `AFINETK`'s PROTMAN module name is `TCPIP$`; that is a Protocol Manager registration, not a
device header [OBS-RE].

**Strategy commands** [OBS-RE]:

| device | commands answered | everything else |
|---|---|---|
| `INET$` | 00h INIT; 0Dh, 0Eh DONE; 10h IOCtl (section 7); **1Fh INIT_COMPLETE: DONE, no work** | 8103h |
| `IFNET$` | 00h INIT (same reply as INET$'s); 0Dh, 0Eh; **14h DEINSTALL**: DONE, and sets an internal "displaced" flag | status F34Eh |
| `AFINET$` | 00h INIT; 0Dh, 0Eh DONE; 10h IOCtl (section 13); 1Fh INIT_COMPLETE (section 3) | 8103h (04h included) |
| `AFOS2$` | 00h, 0Dh, 0Eh, 10h, 1Fh | not read |

`IFNET$` has no IOCtl and no ring-3 opener [OBS-RE]. DEINSTALL (14h) is what the kernel sends an
installed character device when a later `DEVICE=` driver declares the same name: `IFNET$` agrees to be
replaced. **The "displaced" flag is set from load**, not only by DEINSTALL [OBS-RE: SOCKETSK.SYS data
word 0159h (object 1) is 0001h in the load image]:

- writers: IFNET$'s 14h arm sets it to 1 (object 2 at 6496h); IDC 5 with domain 2 (AF_INET) clears it
  (object 2 at 099Eh); a second IFNET$-shaped routine at object 2 07D7h also clears it (at 0831h), and
  no fixup or near-call immediate references that routine [OBS-RE];
- readers: IDC AX 6 (section 5, object 2 at 650Eh), and CALL_INIT's path (object 3 at 7F05h), which
  passes 19h to an allocator at object 3 7E40h when the flag is set and the word at data 01A2h when it
  is clear [OBS-RE; what 7E40h allocates and what 01A2h holds are not read].

So IDC 6 answers 1 from load until AF_INET registers, and again after an honoured DEINSTALL. It does
not mean "another IFNET$ provider displaced this one". No caller of IDC 6 was found.

**Who opens what** [OBS-RE]: `INET$` - TCPIP32, CNTRL, SLIP, PPP, INETDBG (ring 3), TCPBEUI (ring 3
at its init, then ring 0 through the returned entries), AFOS2 and AFINETK (AttachDD); `AFINET$` -
CNTRL, INETCFG, IPGATE, SX/SXSTOP, NETWKSTA.200 (ring 0); `AFOS2$` - CNTRL. SO32DLL, TCP32DLL, the
16-bit TCPIPDLL and RXSOCK make no gate call of their own; they go through TCPIP32's exports.

---

## 2. Driver INIT, step by step

**No address family talks to SOCKETSK at INIT** [OBS-RE]. Each INIT sets up its own state only.

### 2.1 SOCKETSK.SYS (Strategy 00h)

The Strategy entry stores the DevHlp pointer from the INIT packet, then runs, in order [OBS-RE]:

| # | step |
|---|---|
| 1 | formats a version/number string (nothing is printed by INIT) |
| 2 | an internal step with no external calls |
| 3 | parses the `DEVICE=` arguments (switches below) |
| 4 | `/V` given: a verbose call through an unresolved import |
| 5 | **DevHlp 2Dh AllocGDTSelector, CX = 3** (published later as `PDDBuffer.GDTsels`, "for AnyNet") |
| 6 | an internal step with no external calls |
| 7 | **DevHlp 24h GetDOSVar 13** (interrupt level) |
| 8 | **DevHlp 63h AllocateCtxHook** (EBX = -1); the hook refills the mbuf page pool (below) |
| 9 | GetDOSVar 1 (Global InfoSeg) and 2 (Local InfoSeg) |
| 10 | **if the GIS major version (GIS+15h) >= 20: DevHlp 50h RegisterPDD("SOCKET$", entry)** - the entry `VDOSTCP.VDD` calls |
| 11 | keeps copies of the GIS pointer; GetDOSVar 7 and 8 (yield and TCYield flags [INF]) |
| 12 | **GetDOSVar 9 (DOSTables), and stores DOSTable+72h = `&_TKSSBase`**, which its 32-bit code uses to turn a stack offset into a flat address (the "sstods" pattern of IBM's `SAMPLES/TCPIPTK/R0LIB32` [DOC-IBM]) |
| 13 | reply: end of code and end of data = the whole objects, BPB 0, **DONE** |

**There is no failure path**: no DevHlp result fails INIT; a failing call leaves its cell unset
[OBS-RE]. **Not done at INIT**: the CR3 window, the socket tables and the gate - those are CALL_INIT's
(section 4) and the first gate fetch's (section 6). `IFNET$` is linked only because it is the second
header in the chain.

**Switches** (case-insensitive; the shipped line has none) [OBS-RE]: `/C`, `/C:1` (a debug port),
`/F` (all debug/trace flags on), `/GDT:n`, `/MEM:n` (default 75), `/MBUF:n` (default 80), `/UIS:0`
(changes CALL_INIT and the select path), `/V` (verbose).

**The context hook** [OBS-RE]: it is armed only at interrupt time, by the page/cluster allocators,
when the free 4 KB page count drops below twice the minimum; the hook body runs at task time, frees
idle chunks and tops the page pool back up to twice the minimum. So an allocation short at interrupt
time takes what is there and the pool is refilled later, where allocation may block.

### 2.2 AFINETK.SYS (Strategy 00h)

The Strategy entry stores the DevHlp pointer and, **before the INIT body, makes two DevHlp 2Dh
AllocGDTSelector calls of CX = 1 each** [OBS-RE]. The INIT body, in order:

1. builds its version string into its banner (no DevHlp);
2. **registers with the Protocol Manager**: DosOpen `PROTMAN$`, DosDevIOCtl category 81h function 58h,
   opcode 1 GetPMInfo then opcode 2 RegisterModule, module `TCPIP$`; it counts the binding list into
   `bindings` (SIOCGIFBOUND's first field, section 14). Results: 0 registered; 1 "Protocol Manager not
   installed"; 2 "Unable to register". **INIT still answers DONE either way**, and the driver stays;
   without a binding there is no NDIS interface, `bindings`/`bound` stay 0, the eight lan slots stay
   placeholders, and lo still works [INF];
3. **GetDOSVar 0Dh** (interrupt level);
4. **the `SET CMPATH` clean-up**: reads `<boot drive>:\CONFIG.SYS` (DosGetInfoSeg, DosOpen, DosRead);
   if it finds `SET CMPATH`, takes **only the first character of the value as a drive letter** and
   DosDeletes nine files from `<c>:\CMLIB\`: `SX.EXE`, `SXSTOP.EXE`, `SXMAP.EXE`, `SXTRACE.EXE`,
   `GWSTAT.EXE`, `PROUTE.EXE`, `PGWSTAT.EXE`, `PGWSPLIT.EXE`, `GATED.EXE`, ignoring return codes. No
   `SET CMPATH`, or the open fails: nothing is deleted. These are the Communications Manager copies of
   the tools that issue AFINET$ 5Fh [INF];
5. **GetDOSVar 1** (Global InfoSeg; INIT reads the GIS selector from it) and 2 (Local InfoSeg);
6. reply: end of code below the INIT-only tail (that code is discarded), all data, **DONE**.

### 2.3 AFOS2.SYS (Strategy 00h)

The Strategy entry stores the DevHlp pointer, **makes one DevHlp 2Dh AllocGDTSelector of CX = 1**,
then INIT: parses its switches (`/C`, `/C:1` debug port; `/V` verbose, with a call through an
unresolved import; `/F...` debug flags), saves DS, and answers DONE with both objects whole
[OBS-RE].

---

## 3. Family registration at INIT_COMPLETE

At INIT_COMPLETE (1Fh), each family driver attaches to SOCKETSK and registers [OBS-RE]:

1. **`AttachDD("INET$")`** (DevHlp 2Ah) into its own attach table;
2. **SOCKETSK IDC AX = 5** (DS = the IDC DS) with `(domain, 16:16 domain-init entry)`: AFOS2 domain 1,
   AFINETK domain 2. The entry is a 16->32 thunk to the family's domain-init routine (section 4).
3. **AttachDD fails, or IDC 5 returns a negative value: status 810Ch** - the driver stays loaded but
   unregistered. Otherwise DONE.

SOCKETSK's IDC 5 (section 5) stores the entry in slot `domain` and returns `80h + domain`.

**`AFINET$` 0Bh/FAh** [OBS-RE]: AFINETK's Strategy routes an IOCtl whose category/function word is
**FA0Bh** (both bytes must match) to the same INIT_COMPLETE handler, parm and data ignored: DONE or
810Ch. **NETWKSTA.200** issues it at its FS_INIT, so AF_INET registers early if the redirector's IFS
init runs before the kernel's INIT_COMPLETE round. A second registration overwrites the same slot
(IDC 5 stores, it does not check), so the repeat is harmless.

---

## 4. CNTRL.EXE and CALL_INIT

### 4.1 CNTRL.EXE, in order

`CNTRL.EXE` is a `RUN=` program; its `printf` goes nowhere [OBS-RE]:

| # | call | on failure |
|---|---|---|
| 1 | `DosCreateMutexSem("\SEM32\INET")` | message, **exit 1** |
| 2 | `DosAllocSharedMem("\SHAREMEM\INETXXX", 10)` | "CNTRL is already running", **exit 1** |
| 3 | `DosSetPriority(PRTYS_PROCESS, PRTYC_TIMECRITICAL, +4, 0)` | ignored |
| 4 | `DosOpen("INET$")` | "Error %d opening INET$", **exit 1** |
| 5 | **gate fetch** `DosDevIOCtl(INET$, 0Bh, FFh, parm 6 bytes)` - refused before CALL_INIT (4.3), so CNTRL uses `DosDevIOCtl` for everything after | rc ignored |
| 6 | `DosOpen` `AFINET$`, `AFOS2$`, `MPTN_NB$` | each tolerated (handle 0) |
| 7 | `DosQuerySysInfo(11, 12)`; major >= 20: **7Ah (CALL_20) to INET$, then to AFINET$** if open | rc printed only |
| 8 | major == 20: **62h (CALL_INIT) to AFINET$, AFOS2$, MPTN_NB$**, each if open, no parm/data | rc printed only |
| 9 | **62h to INET$** | rc printed only |
| 10 | only if `AFINET$` is open: four threads (4.4), each `DosCreateThread` on a 10 000-byte stack | **exit 1** |
| 11 | main thread: forever `DosSleep(60000)`, then **`AFINET$` 65h** (the ARP tick) | rc ignored |
| - | no `AFINET$`: "Startup Complete.", then `DosSleep(3 600 000)` forever | |

CNTRL never exits once running except at steps 1, 2, 4 and 10. **It never issues 5Ah**: its 5Ah loop
is dead code [OBS-RE].

**Consequence**: CNTRL's own 62h to `AFINET$` is sent before INET$'s CALL_INIT has run the family
inits, so `AFINET$` refuses it (8103h, rc 22) - IBM's binaries tolerate it [OBS-RE; the rc itself not
measured].

### 4.2 INET$ 62h CALL_INIT

The 62h handler runs once [OBS-RE]:

1. maps a window onto the current page directory (it reads CR3 and later rewrites the window's PTE on
   every user-buffer check), a 64 KB VMAlloc and LinToPageList of it (failure is a halt);
2. initialises the socket-number allocator and the 4096-bucket socket hash (`/UIS:0` skips one step);
3. **for each of the 45 domain slots holding a registered entry, far-calls it with one argument: SOCKETSK's
   registration callback**;
4. DONE, and only then sets SOCKETSK's "initialized" flag.

**A second 62h** finds the flag set and answers DONE with no work, on the gate, the IOCtl and the IDC 4
path alike [OBS-RE]. The family domain inits are one-shot too.

**The callback is a vector exchange** on a block the family owns [OBS-RE]: on the way in SOCKETSK
reads the family number in `block[0]`; family 2 also passes its SLIP handlers (which enable INET$
C0h-C6h) and `&ip_id`, `&in_ifaddr`, `&ifnet`; families 28h (FWIP) and 29h (IPSEC) pass hooks. On the
way out SOCKETSK **overwrites the block with `struct PDDBuffer`**, its service vector (section 5).

**AFINETK's domain init** [OBS-RE]: calls the callback; adds **inetdomain** and **routedomain** through
the vector's `net_add_domain`; attaches the eight lan interfaces (section 14), then runs the ip, udp,
tcp, raw, route and igmp inits; **last, sets AFINET$'s "initialized" flag** (its only writer). AFOS2's
domain init calls the callback, copies the vector into its own globals, adds its `lipc` domain through
`AddDomain`, and locks its 32-bit code with the vector's `lockcode32`.

### 4.3 The gating (trap)

- **The trap**: `TCPIP32`'s DLL init fetches the gate (`DosDevIOCtl(INET$, 0Bh, FFh)`) and a stack that
  "is loaded" looks like it should answer.
- **The fact** [OBS-RE]: until CALL_INIT, SOCKETSK's handler for **FFh, C0h-C6h, F2h and F4h answers
  8103h** - the gate fetch included. Through the gate itself those numbers are inert (EAX 0, block
  untouched, section 6). `TCPIP32` retries the fetch **5 times, 30 s apart**, so a DLL load before
  CNTRL has run stalls up to 2.5 minutes and then fails [OBS-RE].
- **`AFINET$` answers 8103h to every function until its "initialized" flag is set**, i.e. until INET$'s
  CALL_INIT has run AFINETK's domain init [OBS-RE]. `AFOS2$` has no such flag: its 60h/62h/68h are DONE
  at any time.
- **The tell**: socket programs hang for minutes at load and then fail, with the drivers loaded and no
  `RUN=CNTRL.EXE` (or CNTRL dead before step 9).

### 4.4 CNTRL's threads

Started only when `AFINET$` is open [OBS-RE]:

| thread | loop | what the driver does |
|---|---|---|
| pffasttimo | `DosSleep(200)`, **INET$ 63h** | **never returns**: SOCKETSK loops forever, sleeping and walking the domain list calling each protosw's fast timeout hook (BSD `pffasttimo`) |
| pfslowtimo | `DosSleep(500)`, **INET$ 64h** | the same with the slow timeout hook (`pfslowtimo`); never returns |
| afinetdebug | **AFINET$ 60h** with a 512-byte parm, until rc 0 | blocks until duplicate-address text is queued (section 13.4); CNTRL then shows it in a VIO popup and loops |
| watchdog | **AFINET$ 63h** | **never returns**: every 30 s checks each bound adapter that is UP through the NDIS side |

The main thread's **AFINET$ 65h every 60 s** is the ARP ageing tick (section 13.5). If 63h/64h
returned, CNTRL would loop on them every 200/500 ms; harmless but busy.

**An interrupted wait** [OBS-RE: each handler's loop, read in SOCKETSK.SYS and AFINETK.SYS]: none of
the four answers an error. INET$ 63h and 64h run the timer routine, block for 200 or 500 ms on their
own ID, discard the block's result and loop - an interrupt only ends one sleep early. AFINET$ 63h
blocks 30 s on ID 2Ah, runs its adapter pass and blocks again: its block routine answers 0 when woken
and 1 for both a timeout and an interrupt, so the handler's test for a result of 2 never fires and an
interrupt, like a timeout, costs one early adapter pass. AFINET$ 60h blocks with no timeout, ignores the result and proceeds as if woken: it
copies out whatever strings are queued (usually none), clears the count and answers DONE - so an
interrupted 60h is rc 0 with no text. What the kernel does with a never-returning handler whose
thread is being killed is not read.

---

## 5. SOCKETSK's IDC entry and the PDDBuffer service vector

**Convention** [OBS-RE]: the caller does `AttachDD("INET$")` (DevHlp 2Ah) for `{IDC offset, IDC
selector, IDC DS}`, loads **DS = the IDC DS and AX = the function**, and far-calls the entry;
arguments are on the caller's stack, results in AX or through a pointer argument. `INET$` and `IFNET$`
share the entry. **AX outside 1-7 comes back as AX - 7, no error** [OBS-RE: the entry's dispatch chain
in SOCKETSK.SYS, object 2 at 64A7h-64BFh]: it decrements AX once per function, testing for zero, and
falls through to `retf` - so AX 99 returns 92 and AX 0 returns FFF9h. It does not come back unchanged.

| AX | what it does | arguments -> result | used by |
|---|---|---|---|
| 1 | **AddDomain** (the same routine as `PDDBuffer.AddDomain`): link a `struct domain` | far `struct domain *` | a late family [INF] |
| 2 | **the vector exchange** (the CALL_INIT callback): caller's block in, `PDDBuffer` out | far block | late add-on PDDs (FWIP 28h, IPSEC 29h) [INF] |
| 3 | writes the **16-bit ring-0 socket entry** into the caller's far dword | far `ULONG *` | `r0lib.lib` (16-bit) |
| 4 | **submit a category-0Bh request packet**: 69h -> CALL_ENTRYS (section 7.3); any other function -> the IOCtl dispatcher, with the packet's +0Fh taken as an **already-flat** dword block (no word-format conversion); category must be 0Bh | far request packet | the code Strategy 10h ends in |
| 5 | **register an address family**: `(domain < 2Dh, 16:16 domain-init entry)`, stored in slot `domain` (overwriting), returns `80h + domain`; domain 2 also clears IFNET$'s "displaced" flag | 3 words | AFOS2 (1), AFINETK (2) at INIT_COMPLETE |
| 6 | AX = 1 if IFNET$'s "displaced" flag is set, else 0 | - | none found |
| 7 | writes the **32-bit ring-0 socket entry** into the caller's dword | far `ULONG *` | `r0lib32.lib` |

**IDC 5 out of range** [OBS-RE: IDC 5's body, SOCKETSK.SYS object 2 at 097Ah]: a domain below 0
(compared signed) or at or above 2Dh returns **AX = FFFFh** before anything is written - no slot, no
count, IFNET$'s flag untouched.

**Where the arguments are** [OBS-RE: SOCKETSK.SYS object 2 at 64A5h-6524h; AFOS2.SYS object 2 at 0406h,
AFINETK.SYS object 2 at 1DFEh]: the entry does `mov bp,sp` with nothing pushed and reads `[bp+16h]`,
`[bp+18h]`, `[bp+1Ah]` - the first argument is 16h above SP at the entry, and the first argument is the
lowest. IBM's callers call through a wrapper that pushes BP, DI, SI, BX, CX, ES and DS (0Eh bytes)
before the far call, so their own caller's arguments land there: 4 (the wrapper's far return) + 0Eh +
4 (the entry's far return). A caller that pushes its words directly above the far call is read 12h
bytes too low - for IDC 5 the domain comes from a saved register, and a selector-sized value is out
of range (FFFFh). The tell: IDC 5 answering FFFFh to a domain the caller knows is valid. Measured on
WSeB through a ring-0 caller built in that frame shape: IDC 5 domain 2 answers 82h [OBS].

**IDC 4's packet status** [OBS-RE: SOCKETSK.SYS object 2 at 19C5h; object 3 at F0D9h, EF51h, EA10h,
F3ADh, F0F9h]: success **ORs** the Done bit into the status the caller left there - the 69h body
(object 2 at 19C5h) and the dispatcher after every handler (object 3 at F0D9h) - while an error is
stored whole: 8103h for a category other than 0Bh (EF51h, before the OR), for a function with no
handler (EA10h, F3ADh) and for a gated function before CALL_INIT (F0F9h). A socket call's error goes
to the block's err slot, and the status only gets Done. Measured on WSeB with the status pre-loaded
with EEEEh: 69h, 40h and 56h come back EFEEh, and 68h (no handler) comes back 8103h [OBS]. A caller
that zeroes the status first cannot tell the OR from a store. Not read: the case bodies of object 3's
F0E2h jump tables (C0h-C6h, 32h-3Fh) and the other socket handlers; all return through F0D9h's OR,
but whether any also stores its own status is not established.

AX after IDC 4 is not established.

**The ring-0 libraries** [DOC-IBM: Toolkit `SAMPLES/TCPIPTK/R0LIB32/readme`; OBS-RE: the library object
code]: `r0lib32.lib`'s `sock_init()` does AttachDD INET$ and IDC 7; each call then builds **exactly the
gate's dword block** on its own ring-0 stack and calls `entry(call number, &block)` (cdecl). The entry
converts the block pointer as an SS-relative offset with `_TKSSBase`, so **the block must be on the
caller's ring-0 stack, at task time**. Results: `err != 0` -> `FFFF0000h | err` (raw BSD errno), else
`res & FFFFh`. `r0lib.lib` (16-bit, IDC 3) builds the 16-bit word-format block instead.

**`struct PDDBuffer`** [DOC-IBM: Toolkit `H/entry.h`, "IBM CONFIDENTIAL / OCO"]: the vector SOCKETSK
writes into each family's block - mbuf routines (`m_get`, `m_free`, clusters of 4 KB, `m_pullup` ...),
`so*`/`sb*` routines (`soreserve`, `sbappend*`, `sonewconn1`, `soisconnected`, `sbwait` ...), the
socket hash, the domain list, `hostid`, the 3 GDT selectors, the user-level calls (`socket`, `connect`,
`sosetopt`, `sendit`, `recvit` ...), `AddDomain`, the GIS/LIS pointers, `sleep`/`wakeup`, `_CDevHelp`,
`ptkssbase`, `pffindproto`, `splon`/`sploff`, and AF_INET's `ip_id`/`in_ifaddr`/`ifnet` handed on to
every later family. SOCKETSK fills it field for field in the header's order; this build is compiled
with `PERF_HTTP` and `KEE` and without `OFFLOAD` and `SMP` [OBS-RE]. The functions are 32-bit near
cdecl with BSD 4.4 signatures (`soreserve(so, snd, rcv)`, `m_get(how, type)`); callers hold the
network spl as in BSD [INF]. `struct R0Buffer` (same header) is the R0-application counterpart; no IDC
function was found that fills one.

---

## 6. The gate

### 6.1 The fetch

`DosDevIOCtl(INET$, category 0Bh, function FFh, parm 6 bytes, data NULL)` [OBS-RE: TCPIP32's call
site]. SOCKETSK's FFh handler calls `KernDynamicAPI(worker, 2, 0, &sel)` once (KEE 70, a 32-bit gate
with two dword parameters onto a linear worker) and writes **`sel << 16` as one dword at parm +0**
[OBS-RE]. The caller sees **parm +0..1 = 0, +2..3 = the selector, +4..5 = its own input bytes
unchanged** - the IOCtl path copies 6 bytes in and 6 bytes back; **no length is consulted** and there
is no "too short" error [OBS-RE, OBS: parm `00 00 48 3b 5a 5a`, cb 6]. Refused before CALL_INIT
(section 4.3). Issued by TCPIP32, SLIP, PPP and INETDBG [OBS-RE].

### 6.2 Dispatch (trap)

A far call through the gate selector with **EAX = the call number and the dword block as the
argument** [OBS-RE]:

- **The call number is masked to its low byte**: `n = EAX & FFh`, so 140h is 40h (socket)
  [OBS-RE, OBS: gate 140h created a socket].
- SOCKETSK's table has 256 records `{request-packet handler, entry-trace name, exit-trace name, direct
  handler}`. If the record has a direct handler and tracing is off, the gate jumps there - only **45h
  sendto, 46h send and 4Ch send_file** have one. Otherwise it builds a fake request packet (category
  0Bh, function n, +0Fh = the caller's block, status 0) and runs the IOCtl dispatcher.
- **The gate returns EAX = 0 whatever the handler did**; results travel in the block's last two
  dwords, `res` and `err` (raw BSD errno).
- **An unassigned number** (200 of the 256 slots, plus 68h, 69h and CAh-CFh on this path) gets a handler
  that writes 8103h into the fake packet nobody reads: **EAX = 0 and the block untouched**, so TCPIP32
  returns its pre-zeroed result, 0, with `sock_errno` unchanged [OBS-RE; OBS: 4Ah, 65h, 80h, 5Ah, 7Dh,
  68h, CAh - EAX 0, no block dword changed].
- Through `DosDevIOCtl(INET$, 0Bh, n)` the same unassigned numbers give rc 22 (section 7.1).
- **The tell**: a call "succeeds" with result 0 and nothing written - suspect an unbuilt or mis-numbered
  call, not success.

### 6.3 Assigned numbers and blocks

Call names: `H/genio.h` [DOC-IBM]. Blocks are dwords, inputs then `res, err` [OBS-RE: TCPIP32's 31
gate sites, exhaustive]:

| n | name | block | notes |
|---|---|---|---|
| 40 | CALL_SOCKET | `[domain, type, protocol, pool flag, res, err]` | the flag picks the number pool (section 9.2) |
| 41-44 | BIND, LISTEN, ACCEPT, CONNECT | per BSD argument order, then res, err | |
| 45 | SENDTO | `[s, buf, len, flags, to, tolen, pid, res, err]` | pid appended by TCPIP32, **never read** by SOCKETSK |
| 46 | SEND | `[s, buf, len, flags, pid, res, err]` | pid ignored |
| 47, 48, 49 | SENDMSG, RECVFROM, RECV | | SENDMSG carries a pid too |
| 4C | SEND_FILE | 14 slots | direct handler only; through any packet path the 0 handler would be called. The file offset + byte count is checked against the file size as a **32-bit sum, which wraps** [OBS-RE: SOCKETSK.SYS send_file]; TCPIP32 refuses a call without MSG_CLOSE (800h) [OBS] |
| 50, 51 | RECVMSG, SHUTDOWN `[s, how, res, err]` | | |
| 52, 53 | SET/GETSOCKOPT | | section 11 |
| 54, 55 | GETSOCKNAME, GETPEERNAME | | |
| 56 | CLOSE `[s, res, err]` | | section 9.3 |
| 57 | IOCTL `[s, cmd, data, len, res, err]` | | section 10 |
| 58 | SELECT (`os2_select`) | | section 9.5 |
| 59 | GETHOSTID `[&id, ...]` | | section 14.4 |
| 5B | SYSCTL (6 args + res, err) | | section 12 |
| 5C | WINSELECT | | BSD `select` |
| 5E | ACCEPTEX | 8 args + res, err | only `*accept_s = -1` is accepted (else EOPNOTSUPP); waits for the first data before returning; a NULL or bad receive buffer skips the receive [OBS; DOC-IBM tcppr: wakes only after the first data block] |
| 61 | GETVERSION `[*version]` | | writes `6.3000`, a NUL, then the driver's INIT banner bytes - 65 bytes in all; string length 6; res 0, err 0 [OBS: WSeB, through TCPIP32, the gate and the IOCtl path alike] |
| 62, 63, 64 | CALL_INIT, UIPCTIM1/2 | none | CNTRL, as IOCtls (section 4) |
| 6E | CANCEL (`so_cancel`) `[s, res, err]` | | |
| 6F | PUSH | `[s, 0, flag]` | tests and clears a socket bit, writes 1/0 into slot 2; 38 for a bad socket; no caller found |
| 71 | ABORT (`soabort`) `[s, res, err]` | | zeroes res; a bad or unknown socket -> res -1, err 38; wakes every thread in a call on the socket (they answer EINTR) and waits for them; if the socket is gone afterwards, **only err 38 is written** (res stays 0); then a listener's queued connections are aborted and the protocol's PRU_ABORT runs (TCP: the peer gets an RST) [OBS-RE: SOCKETSK.SYS soabort; OBS] |
| 78, 79 | READV, WRITEV | | WRITEV carries a pid |
| 7A | CALL_20 | none | a no-op |
| 7C | WASCANCEL | | socket >= 8000h or unknown -> slot 0 = 1; 0 only while a so_cancel is pending on the socket, else 1; through the IOCtl path the answer is not written back; no caller found [OBS] |
| C0-C6 | the SLIP set (`struct slpacket`) | | enabled only after AF_INET registered SLIP handlers; 8103h otherwise |
| F0, F1, F3 | debug flags and trace buffer (CALL_GETDBGBUF, CALL_SETDBGFLAG, CALL_FREEDBGMEM) | F1 `[expr, flags, 0, 0]`; F0 packed `{w len/count, flat dest, d 0, d 0}`; F3 `[-, 0, 0, 0]` | INETDBG `-f`, `-d`, `-r`; never an error; see below |
| F2 | SELTOFLAT `[16:16 in, ..., err]` | | flat 0 -> slot 1 = -1, slot 2 = 14; else both 0 |
| F4 | VERIFY `[ptr, mode, len, res, err]` | | bad -> slot 3 = -1, slot 4 = 14 |
| FF | gate fetch | IOCtl parm | 6.1 |

**The debug calls** [OBS-RE: SOCKETSK.SYS object 3 at EC01h (F1), ED02h (F0), EBA5h (F3), F690h (the
expression parser), F8C0h (the buffer read); OBS: INETDBG and a probe on WSeB]:

- **F1** sets the debug-flag word from an expression, or with a 0 pointer only answers it (slot 1). The names
  are the `H/SYS/dprintf.h` `D_*` set - socket 1, sleep 2, afinet 4, afos2 8, tobuffer 800000h, tcpdebug 10h,
  all FFFFFFh - matched case-insensitively **by prefix, in that order**: `s` is socket, `t` is tobuffer (not
  tcpdebug), `tcp` is tcpdebug. Operators `&`, `|`, `~`, `(`; `)` is skipped. An unknown name, or the empty
  string, is 0 - so `inetdbg -f` with no text turns tracing off. Measured: `afinet|afos2` gives Ch, `all&~t`
  7FFFFFh, `bogus` 0. Setting tobuffer allocates a 64K-1 buffer if there is none; if that fails the bit is
  dropped without an error.
- **F0** copies the buffer out oldest-first and **does not consume it**; with socket tracing on it then writes
  a two-line dump header into the buffer, so the header appears in the *next* dump. Before anything has been
  written to a fresh buffer the count is not 0: it is `(0 - buffer address) & FFFFh` zero bytes (53248 on one
  boot). After the buffer has wrapped, freed and been reallocated, an F0 with a nonzero length before the
  first new write stopped the system (TRAP 000E in SOCKETS, CR2 0) [OBS].
- **F3** frees the buffer **and sets the flags to 0** (`inetdbg -r` also turns tracing off). The "wrapped"
  flag is never cleared.
- Through DosDevIOCtl 0Bh, F0h and F1h are converted (section 7.1; F0 writes back the words at +0, +6 and +8
  only) and F3h answers 8103h. The 16:16 converter turns a 0:0 pointer into whatever is on its stack, not into
  a NULL, so IOCtl F1h with a 0:0 pointer does not act as a query.
- Traces: with tobuffer set they go to the buffer; with it clear, to the UART at the port cell + 8 (default
  cell 2F0h, so 2F8h; `/C:1` 3F0h), where no ring-3 program can read them. The `/F` switch on SOCKETSK's
  `DEVICE=` line sets the flags to 00FFFFFFh at INIT and allocates no buffer, so nothing is traced until an
  F1 makes one [OBS: a WSeB boot with `/F`].

`H/genio.h` names a further set (4Ah/4Bh SETINET/GETINET, 5Ah, 5Fh, 60h, 65h-67h, 6Dh, 7Bh, 7Eh/7Fh
...) that **has no SOCKETSK slot** and answers as unassigned on the gate; several are `AFINET$` IOCtl
functions instead (section 13) [OBS-RE].

---

## 7. DosDevIOCtl(INET$, 0Bh, n), the word format, and CALL_ENTRYS

### 7.1 The functions accepted

On `INET$`, Strategy 10h requires **category 0Bh** (else 8103h, rc 22), then runs a 16-bit pre-pass that
converts the caller's **16-bit word-format parm** into the gate's dword block, the dispatcher, and a
post-pass that copies results back [OBS-RE]:

- **converted**: 40h-49h, 50h-59h, 61h, 6Eh, 6Fh, 71h, 78h, 79h, 7Ch, C0h-C6h, F0h, F1h, FFh;
- **passed unconverted**: 62h, 63h, 64h, 69h, 7Ah;
- **everything else -> 8103h, rc 22**, including 4Ch, 5Bh, 5Ch, 5Eh, F2h and F4h [OBS-RE; OBS for 4Ah,
  4Ch, 5Bh, F2h]. Function 80h measured rc 1 instead (ERROR_INVALID_FUNCTION), apparently answered
  before the driver [OBS; the reason not established].
- **69h** is CALL_ENTRYS (7.3); **68h** -> 8103h on every path.

CALL_ENTRYS kind A entries run the same pre-pass/dispatcher/post-pass, with their own scratch (7.3). IDC 4
never reaches the pre-pass: 69h goes to CALL_ENTRYS, any other function to the dispatcher with an
already-flat block (section 5).

### 7.2 The word-format conversion

[OBS-RE: SOCKETSK's pre- and post-pass routines, read from the bytes. OBS, on WSeB's retail stack
through DosDevIOCtl and through CALL_ENTRYS from ring 0, matching the reading except where 7.3 says
kind A differs: the sockaddr restore (bind, sendto, recvfrom, accept); the namelen of accept,
getsockname and getpeername; fromlen; getsockopt's optval for SO_BROADCAST (the option bit, 0020h),
SO_RCVBUF (4 bytes), SO_TYPE and SO_ERROR (untouched), SO_LINGER (word 0 the option bit, word 1 the
caller's own), and optlen never written; FIONREAD and SIOCATMARK; OSIOCGARP's lost hardware address;
select's 8103h refusals; iovec consumption (getsockopt, getsockname and getpeername through
DosDevIOCtl only: the table has no entry for them). The defects paragraph says which were not measured]

**General rules**:
- every `int` is a u16 and every pointer a 16:16 (NULL stays 0); the last two words are `res` (the
  result's low word) and `err` (raw BSD errno, low word);
- words are **sign-extended**, except **level, shutdown's how, the len of send/sendto/recv/recvfrom and
  every pid word, which are zero-extended** - so level FFFFh arrives as 0000FFFFh (SOL_SOCKET) and an
  optname >= 8000h does not match;
- **sockaddrs are converted in place in the caller's buffer**: before the call the 16-bit `{u16
  family}` head becomes 4.4's `{len, family}` (len 6Eh for family 1, 10h for 2, 1Ch for 11h, 10h for
  others, unchanged for family 0); after the call it is turned back (`byte0 = family, byte1 = 0`) - on
  output-only buffers too (accept, recvfrom, getsockname, getpeername);
- socket's pool flag is forced to 0: **sockets made on this path come from the low pool**;
- the converter's scratch is its own stack frame (dword block 80h bytes, a 32h-byte struct scratch, a
  100h-byte iovec/optlen scratch).

**Per function** (16-bit word offsets; `*` = 16:16 converted to flat):

| fn | 16-bit block | back to the caller |
|---|---|---|
| 40 socket | `+0 domain, +2 type, +4 proto, +6 res, +8 err` | res, err |
| 41 bind, 44 connect | `+0 s, +2 *name, +6 namelen, +8 res, +A err` | name restored |
| 42 listen | `+0 s, +2 backlog, +4 res, +6 err` | |
| 43 accept, 54 getsockname, 55 getpeername | `+0 s, +2 *name, +6 *namelen, +A res, +C err` | **`*namelen` <- the caller's own input value**; the stack's length is lost (kind A's accept: the stack's length, 7.3) |
| 45 sendto | `+0 s, +2 *buf, +6 len, +8 flags, +A *to, +E tolen, +10 pid, +12 res, +14 err` | to restored |
| 46 send | `+0 s, +2 *buf, +6 len, +8 flags, +A pid, +C res, +E err` | |
| 47 sendmsg | `+0 s, +2 *msg, +6 flags, +8 pid, +A res, +C err` | if err = 0 the caller's iovec is consumed by res |
| 48 recvfrom | `+0 s, +2 *buf, +6 len, +8 flags, +A *from, +E *fromlen, +12 res, +14 err` | **`*fromlen` never written back** |
| 49 recv | `+0 s, +2 *buf, +6 len, +8 flags, +A res, +C err` | |
| 50 recvmsg | `+0 s, +2 *msg, +6 flags, +8 res, +A err` | iovec consumed; flags word <- the flags slot; namelen/controllen not written back |
| 51 shutdown | `+0 s, +2 how, +4 res, +6 err` | |
| 52 setsockopt | `+0 s, +2 level, +4 optname, +6 *optval, +A optlen (unread), +C res, +E err` | |
| 53 getsockopt | `+0 s, +2 level, +4 optname, +6 *optval, +A *optlen, +E res, +10 err` | per optname (below); **`*optlen` never written back** |
| 56 soclose, 6E so_cancel, 71 soabort | `+0 s, +2 res, +4 err` | (71 passes only `[s]` in) |
| 57 ioctl | `+0 s, +2 cmd, +4 *data, +8 res, +A err` - **no len word** | per command (below) |
| 58 select | `+0 *array (u16 each), +4 nr, +6 nw, +8 ne, +A timeout (32-bit), +E res, +10 err` | array narrowed back (all n low words) |
| 59 gethostid | `+0 *hostid (u32), +4 res, +6 err` | the stack writes the u32 directly |
| 61 getversion | `+0 *version, +4 res, +6 err` | |
| 78 readv | `+0 s, +2 *iov, +6 iovcnt, +8 res, +A err` | iovec consumed if err = 0; **a NULL iov is passed as 0 and the call made: res 0, err 22 (EINVAL)** [OBS] |
| 79 writev | `+0 s, +2 *iov, +6 iovcnt, +8 pid, +A res, +C err` | iovec consumed if err = 0 |
| C0-C3, C6 | the parm is passed unconverted (flat) | |
| C4, C5 | as C0, with the 16:16 at parm+0Ah converted in the caller's block | restored |
| FF | 6 bytes copied in and back | |

**Structures**: a 16-bit iovec is `{16:16 base, u16 len}` (6 bytes) -> `{flat, zx len}`; **iovcnt
(or a msghdr's iovlen) is not capped, and more than 32 entries overrun the frame**. *Consumption*
walks the caller's iovec with the byte count, advancing each base's offset and reducing each len,
zeroing whole entries. The 16-bit msghdr is the 4.3 shape `{*name, namelen, *iov, iovlen, *accrights,
accrightslen}` (18 bytes). **select**: `n = nr + nw + ne` (signed 16-bit); **n > 1024 or a NULL array
-> 8103h with no res/err** (so a NULL-array select used as a sleep fails here); the socket words are
sign-extended into one 4 KB pool page (no page -> 8103h).

**setsockopt**: SO_LINGER (80h) takes two words, each sign-extended, into an 8-byte linger (optlen 8);
**every other optname reads one word from optval, sign-extended, optlen 4** (so SO_SNDBUF 65535
arrives negative); the caller's optlen is never read; NULL optval -> 0. **getsockopt** writes back
**only for optnames 1, 4, 8, 10h, 20h, 40h, 100h, 200h, 1010h (one word), 1001h and 1002h (a full
dword), and 80h (two words)**; any other optname (SO_TYPE, SO_ERROR, the LOWAT/TIMEO set) leaves
optval as the caller gave it. The optname compares as a full dword.

**ioctl**: the 16-bit cmd is the low word of the BSD `ioc()` number; the converter rebuilds `cmd32 =
dir | len << 16 | cmd16` and a converted copy of the data:

| cmd16 | len | conversion | back to the caller |
|---|---|---|---|
| 667D, 667E (FIOASYNC, FIONBIO) | 4 | 4 raw bytes | data word <- the input |
| **667F (FIONREAD), 7307 (SIOCATMARK)** | 4 | 4 raw bytes | **data word <- the caller's input, not the answer** (kind A: the answer, 7.3) |
| 690C, 6916, 6933, 6934 (sets) | 20h | ifreq: name, sockaddr at +10h | data word 0 <- an uninitialised word |
| 690D, 690F, 6912, 6915 (the O... gets) | 20h | ifreq + sockaddr | name and the 16-byte (osockaddr) sockaddr copied back |
| 690E, 6913 (sets) | 20h | ifreq + sockaddr | data word 0 <- uninitialised |
| 6910 / 6911 (S/G IFFLAGS) | 20h | name, 4 raw bytes at +10h | 6911: name and the dword |
| 6917 / 6918 (G/S IFMETRIC) | 20h | name, word at +10h sign-extended | 6917: name and the word |
| 6998 / 6999 | 20h | name, 16:16 at +10h -> flat | |
| **6914 (OSIOCGIFCONF)** | 8 | `{u16 len, 16:16 buf}` -> `{sx len, flat buf}` | ifc_len <- the new length's low word; the entries are written straight into the caller's buffer |
| 691E, 6920 / 691F (SARP, DARP / OGARP) | 24h | arpreq: two sockaddrs, flags sign-extended | 691F: **only the two families and arp_flags come back - the hardware address is lost** |
| 720A, 720B (ADD/DELRT) | 40h | rtentry, 40h bytes | (see defects) |
| 6E2D | - | the caller's buffer passed flat | data word <- the buffer's offset word |
| 6E30, 6E33 | - | the caller's buffer passed flat | nothing |

**Any cmd not listed leaves cmd32, data and len uninitialised.**

**Defects in IBM's converter**: **an accept with a NULL namelen traps in ring 0** at the post-pass
write [OBS]. Static, not measured: the 40h-byte rtentry of 720Ah/720Bh is written into the 32h-byte
scratch and overruns the dword block's socket/cmd/data slots; "set" ioctls write an uninitialised word
over the caller's data word 0; a NULL ioctl data pointer is dereferenced in the post-pass at ring 0
[INF]; iovcnt > 32 overruns the frame; unlisted cmds pass garbage. None affects `TCPIP32`, whose gate
takes the 32-bit block directly.

### 7.3 CALL_ENTRYS (69h)

Through Strategy 10h or IDC 4, function 69h writes a **42h-byte table through the parm pointer, with no
length check and no "initialized" check** (it works before CALL_INIT) [OBS-RE]:

| offset | content |
|---|---|
| +0 | u16 **SOCKETSK's IDC DS** |
| +2 ... +41h | **16 far pointers to 16-bit entries**, in this order: socket, bind, send, recv, recvfrom, sendto, connect, accept, listen, **select**, soclose, ioctl, setsockopt, **readv**, **writev**, so_cancel |

There is no getsockopt, get*name, shutdown, sendmsg/recvmsg, gethostid or sysctl entry. Through the gate
69h is inert (section 6.2).

**Calling convention** [OBS-RE]: `entry(RP far *)` - **one 16:16 argument, a request packet whose
+0Fh holds a 16:16 pointer to the call's word-format parm** (7.2); 16-bit far call, **the caller pops**
(plain `retf`); the entry sets its own DS and stamps +0Dh (0Bh) and +0Eh (the call number) itself;
**task time only**; no ownership check.

- **Kind A** (13 entries): DevHlp 57h VMAlloc of 100h bytes as scratch, then the `INET$` IOCtl path's
  pre-pass, dispatcher and post-pass, then VMFree; AX = 0 on return. **The scratch differs**
  [OBS-RE]: the dword block at +0 (3Ch), the struct scratch at +3Ch (3Ch), the iovec scratch at +7Ch
  (16 iovecs), and the two dwords the IOCtl path keeps apart - the stack's length or answer and the
  caller's saved input - at **one address, +78h**. So **accept, FIONREAD and SIOCATMARK return the stack's
  value through kind A** (accept measured: namelen 20 in, 16 back
  [OBS]); more than 16 iovecs overrun the block itself; a route add/delete's rtentry overruns into
  +78h rather than the dword block.
- **Kind B** (select, readv, writev): no VMAlloc; jumps to 32-bit handlers that take the 16-bit parm
  directly, write res/err back as words, set DONE. Differences from the IOCtl path: select compares n
  **unsigned** (n > 1024 or n < 0 -> 8103h) and **zero-extends** the socket numbers; readv/writev
  zero-extend s and iovcnt, **refuse iovcnt > 16 with err 22 (EINVAL), res 0, no call**, and convert
  the iovec into an mbuf (none -> err 55 ENOBUFS). Measured [OBS]: readv with 17 entries -> DONE, err
  22, res 0, no call; with 16 -> the data and the consumption; select counts summing to -1, 1025
  entries and a NULL array -> 8103h, res untouched. What follows kind B's skipped conversion of a NULL
  iovec was not read or measured. SOCKETSK's IDC entry (section 5) was not measured: a CALL_ENTRYS soclose trapped the
  stack before it ran (a NULL packet pointer reaching the soclose entry's worker; its origin not
  established).

**The consumer is TCPBEUI.OS2** (NetBIOS over TCP/IP) - the only binary under `IBMCOM`, `MPTN` and
`IBMLAN` that issues 69h [OBS-RE, byte census]. At its init it `DosOpen`s `\DEV\INET$`, issues
`DosDevIOCtl(0Bh, 69h)` and closes the handle; afterwards **its entire IP traffic goes through the
table** [OBS-RE: 86 call sites by byte search]: UDP sendto/recvfrom for the name and datagram
services, connect/listen/accept/send plus readv/writev waiting in select for sessions; recv and
so_cancel are never used. Its setsockopts are SOL_SOCKET SO_KEEPALIVE / SO_BROADCAST / SO_L_BROADCAST
with a `short -1`, optlen 2; its ioctls are 6914h (OSIOCGIFCONF, 16-bit ifconf) then per interface
6911h (SIOCGIFFLAGS) and 6912h (OSIOCGIFBRDADDR, the 4.3 osockaddr form). TCPBEUI owns no thread or
context, so the calls run at task time on the threads entering it - NetBIOS clients' threads in any
process [INF]; blocking calls block those threads.

**Method lesson**: in a 16-bit NE/LX binary, census far calls by byte search; a linear disassembly
sweep desynchronises on embedded data and lost about 80% of TCPBEUI's sites.

---

## 8. socket(): domains, protosw tables, lookup and errors

### 8.1 What is registered

[OBS-RE: protosw tables read from each driver's data object]

| family | domain (driver) | protosw entries (type / protocol), in table order |
|---|---|---|
| **1** AF_OS2 = AF_UNIX = AF_LOCAL | "lipc" (AFOS2) | STREAM/0, DGRAM/0 |
| **2** AF_INET | "internet" (AFINETK) | IP (type 0), DGRAM/17, STREAM/6, RAW/255, RAW/1, RAW/2, **RAW/0 (wildcard)** |
| **39** PF_ROUTE | "route" (AFINETK) | RAW/0 (wildcard) |
| 17 AF_NB | AFNB.SYS | not loaded by a standard install |

AFINETK carries a second AF_INET domain "inetreg" (DGRAM/17, STREAM/6) that it **never registers**.
`mptspref` lists SOCK_SEQPACKET for `socket()` [DOC-IBM], but **no registered protosw has type 5**, so
it answers 44.

### 8.2 The lookup

SOCKETSK's `socket()` [OBS-RE; OBS: 19 combinations measured, all as below]:

1. **Family not registered -> EPFNOSUPPORT (46)** - the general answer for any family no driver
   registered (AF_NB included on a standard install).
2. **protocol = 0**: the first protosw of the family with that type (`pffindtype`), **skipping type-0
   entries**; none -> **ESOCKTNOSUPPORT (44)**.
3. **protocol != 0** (`pffindproto`): an exact `(protocol, type)` match; for SOCK_RAW, the family's
   wildcard raw entry; otherwise **44 if the protocol exists with another type, else EPROTONOSUPPORT
   (43)**.
4. socket record allocation fails -> ENOBUFS (55); number pool full -> **EMFILE (24)**; then the
   protocol's `PRU_ATTACH` (`pr_usrreq(so, 0, 0, protocol, 0)` - the protocol number passed as `nam`)
   and its error.
5. Quirk: for protocol **255 or 2**, SOCKETSK sets INP_HDRINCL in the PCB whatever the family, so raw
   IGMP sockets are header-included as well as IPPROTO_RAW ones.

Examples on a standard install: `socket(2,1,17)` 44; `socket(2,2,99)` 43; `socket(2,3,any)` works;
`socket(2,4|5,0)` 44; `socket(2,5,99)` 43; `socket(2,0,0|6|17)` 44, `socket(2,0,99)` 43 (type 0
cannot select IP's own entry); `socket(39,3,any)` works, `socket(39,1|2,0)` 44, `socket(39,1|2,p)`
43; `socket(1,1|2,0)` works, `socket(1,3,0)` 44, `socket(1,3,p)` 43 (no raw wildcard in AF_OS2);
`socket(17|44|0|3|45, ...)` 46.

### 8.3 IBM's struct domain and protosw

The Toolkit defines neither (`H/SYS`, `H/NET`, `H/NETINET`, `STACK16` searched) [DOC-IBM, absent];
`STACK16/NET/if.h`'s 16-bit `ifnet` does not match the 32-bit one. As used across the driver boundary
[OBS-RE], BSD 4.4 with OS/2 additions:

| struct | layout |
|---|---|
| `domain` | +0 family, +4 name, +8 init, +0Ch externalize, +10h dispose, **+14h protosw, +18h protosw end, +1Ch next**, +20h rtattach, +24h rtoffset |
| `protosw` (stride 32h) | +0 type (u16), +2 domain, +6 protocol (u16), +8 flags (u16), +0Ah input, +0Eh output, +12h ctlinput, +16h ctloutput, **+1Ah usrreq**, +1Eh init, +22h fasttimo, +26h slowtimo, +2Ah drain, +2Eh sysctl |
| `socket` (fields families use) | +0 socket number, +8 so_type, +0Ch so_linger, +10h so_options, +14h so_state (+15h an OS/2 flag byte: bit 0 non-blocking, bit 1 async, bit 2 closing), **+18h so_pcb, +1Ch so_proto**, +3Ch so_error, +40h so_pgid, **+48h so_rcv, +6Ch so_snd** (each: cc, hiwat, mbcnt, mbmax, lowat ... timeo), +98h listen-queue overflow count, +9Ch queue high-water |

**Calls across protosw**: `pr_usrreq(so, req, m, nam, control)` with BSD's PRU numbers (0 ATTACH, 1
DETACH, 2 BIND, 3 LISTEN, 4 CONNECT, 5 ACCEPT, 6 DISCONNECT, 7 SHUTDOWN, 8 RCVD, 9 SEND, 10 ABORT, 11
CONTROL, 12 SENSE, 13 RCVOOB, 14 SENDOOB, 15 SOCKADDR, 16 PEERADDR, 17 CONNECT2; `sosend` also passes
16h, a "send with EOF" OS/2 addition); ATTACH is `(so, 0, 0, protocol, 0)`; **CONTROL is `(so, 11,
cmd, data, ifp = 0)`**; `pr_ctloutput(op 0 get / 1 set, so, level, optname, &mbuf)`;
`pr_sysctl(name, namelen, oldp, oldlenp, newp, newlen)`. SOCKETSK moves data through mbufs and
sockbufs (`sosend`/`soreceive` -> `PRU_SEND`/`PRU_RCVD`) [OBS-RE].

---

## 9. Socket lifetime

### 9.1 Sockets belong to no process

- **The trap**: a socket looks like a per-process handle, closed when its process ends.
- **The fact** [OBS-RE; OBS]: SOCKETSK keeps **no owner and no holder count**. Any process that names a
  valid number uses it, and **one `soclose` by any process closes it for every process**. SOCKETSK
  **never reaps a dead process's sockets**: it has no process-exit hook (no RegisterKrnlExit, OPEN and
  CLOSE are no-ops, the pid TCPIP32 appends is never read). Process-death cleanup is **entirely
  TCPIP32's exit list**, which closes the sockets on the process's list; `addsockettolist` /
  `removesocketfromlist` only edit that per-process list and reach no driver. A socket removed from the
  list outlives its creator [OBS: a child removed two sockets and exited; both kept working].
- **Hand-over** [OBS-RE: census of every `.EXE`/`.DLL` under `MPTN` and `TCPIP`]: one pattern only -
  the parent `accept`s, calls `removesocketfromlist(s)`, starts the child with **the socket number as a
  decimal command-line argument**, and the child calls `addsockettolist(s)` (INETD -> its servers,
  TELNETD -> TELNETDC, REXECD, RSHD, LPD, sendmail). INETD imports no `soclose` at all.
- **The tell**: a "leaked" socket after a crash is normal on IBM; a parent closing a handed-over socket
  kills the child's.

### 9.2 Numbering

One system-wide allocator, a 32 768-bit free bitmap with 0 never handed out, and two pools with their
own **next-fit** cursors [OBS-RE; OBS]:

| pool | numbers | chosen by |
|---|---|---|
| low | **1-2047** | socket's 4th input = 0: SO32DLL's 4.3 `socket`, RXSOCK, the IOCtl/CALL_ENTRYS path |
| high | **2048-32767** | 4th input != 0: TCPIP32's own `socket`/`socketpair` |

Freed numbers are not reused until the cursor comes round; a full pool -> EMFILE (24). `accept`
allocates from the **listener's** pool. The low pool's bound matches the 4.3 bitmask `fd_set`'s
`FD_SETSIZE 2048` [DOC-IBM: `H/STACK16/SYS/select.h`] [INF on the purpose]. Numbers are monotonic across
processes; the first values depend on boot-time users - do not hard-code them.

### 9.3 Close

CLOSE (56h): the number must be **1..7FFFh** and found, else **ENOTSOCK (38)**; then `soclose` wakes
any threads inside a call on the socket and waits for them to drain, aborts incomplete connections,
lingers if SO_LINGER is set, detaches the protocol, frees the socket, and returns the number to the
bitmap [OBS-RE]. **Unread received data is dropped and the close sends FIN, not RST** (as BSD)
[OBS]. A closed TCP socket stays in SIOSTATSO with socket number 0 while its PCB lives (TIME_WAIT)
[OBS].

**A close by another holder** [OBS: one socket, two processes, loopback]: a call another process has
in flight on the socket (a blocked `recv`) returns **-1, EINTR (10004)** at the moment the close
begins - `soclose` wakes it and waits for it to drain; that holder's later calls (`send`, `recv`,
`soclose`) answer **ENOTSOCK (38)**, and the number is not handed straight back (next-fit). The peer
sees FIN, or RST with SO_LINGER {1, 0}.

**FIN, then data, then RST** [OBS]: after the peer's close has delivered FIN (`recv` = 0), a byte
sent towards the closed socket draws an RST, and **the next `recv` answers -1, ECONNRESET (10054)**.

### 9.4 so_cancel

CANCEL (6Eh) on a valid socket wakes threads blocked on it; on a number already closed it answers
ENOTSOCK (38) [OBS-RE; OBS].

### 9.5 select

`os2_select` (58h) takes an array of socket numbers; `select` (5Ch) the counted `fd_set`
(`tcpip-sockets.md` section 2). **A foreign close of a member never wakes a blocked select**, and
`so_cancel` cannot reach it (the number is gone): with no timeout and no other live member it never
returns; when it returns for any other reason (another member ready, timeout) **the whole call fails
-1/ENOTSOCK and nothing is marked** - the array or set comes back exactly as passed [OBS].

---

## 10. ioctl

### 10.1 The path

- **TCPIP32** rejects `len < 4` with EINVAL before the gate, and pre-zeroes `*data` for 667Fh, 7307h
  and 7309h [OBS-RE; OBS].
- **SOCKETSK**: socket 1..7FFFh, found, not closing, else ENOTSOCK; then it **switches on `cmd & FFFFh`
  only - the `_IOW`/`_IOR` length and direction bits are ignored everywhere downstream**, so a STACK16
  `ioc(g, n)` number and a 32-bit `_IO*(g, n, ...)` number are the same command [OBS-RE]. Beware:
  `H/STACK16/SYS/ioctl.h` reuses numbers - `SIOCSIFALLRTB = ioc('i',63)` is the 32-bit SIOCAIFADDR,
  STACK16 33-37 are the 32-bit SIOCGIF* gets [DOC-IBM]. (SO32DLL's 4.3 `IOCTL` rewrites some 'n', 'i'
  and 'r' commands before TCPIP32; those rewrites were not traced.)
- SOCKETSK answers its own commands (10.2); for 'n' 2Ch, 2Dh, 30h-33h it first **stores `len` as a
  dword at `data[0]`**; everything else goes to `pr_usrreq(so, PRU_CONTROL, cmd, data, 0)`, whose
  return is the errno [OBS-RE].
- **AFINETK** (TCP, UDP and raw usrreqs alike): group 'i' -> ifioctl (10.3), 'r' -> rtioctl (10.5),
  't' -> TCP only, everything else -> `in_control` with ifp = 0 [OBS-RE]. Writes into user buffers are
  bracketed by DevHlp VMLock/VMUnlock.
- **PF_ROUTE** sockets: PRU_CONTROL -> **EOPNOTSUPP (45)** [OBS]. **AF_OS2** sockets: AFOS2 answers 'n'
  2Ch (its own socket list, up to 146 records of 224 bytes from +2, length ignored) and 'n' 28h
  (SOCKETSK takes it first); **anything else -> 36** (EINPROGRESS as numbered; SOCE 10036) [OBS-RE;
  OBS].

### 10.2 SOCKETSK's own commands (every family)

[OBS-RE]

| cmd | name | rule |
|---|---|---|
| 667A | FIOBSTATUS | result = low 16 bits of `so_state`; nothing written |
| 667D | FIOASYNC | short != 0 sets async and the sockbufs' SB_ASYNC |
| 667E | FIONBIO | short != 0 -> non-blocking |
| 667F | FIONREAD | writes **a u16** = `so_rcv.sb_cc` (TCPIP32's pre-zeroing hides the upper half) |
| 7307 | SIOCATMARK | u16 = the at-mark bit |
| 7308 / 7309 | SIOCSPGRP / SIOCGPGRP | u16 in/out |
| 730A | SIOCSHOSTID | u32 -> the host-ID global, verbatim (section 14.4) |
| 730E | SIOCSSYN | u32 -> a global (`PDDBuffer.clean_partial_conns`) |
| 6E28 | SIOSTATMBUF | 21Ch bytes of `struct mbstat` |

A bad user pointer on these -> **EFAULT (14)**.

### 10.3 Group 'i' on AF_INET sockets

Order [OBS-RE]:
1. before any interface lookup: 'i' 20/36 (O)SIOCGIFCONF (section 14.3); the ARP commands 30/31/32,
   49/50, 156; 70 SIOCGUNIT; 76 SIOCGIFBOUND; **81 SIOCGMCAST** (the matching address's own multicast
   list from +20h, up to 320 entries; no address -> ENXIO);
2. otherwise `ifunit(ifr_name)`; **no interface -> ENXIO (6)**;
3. the cases below; every other number goes to `in_control(ifp)` and on to the interface's
   `if_ioctl` (none -> EOPNOTSUPP 45). The LAN `if_ioctl` answers 12, 14, 16, 45, 51/52, 63/64, 75, 76
   and the ARP set, and **EINVAL (22) for anything else**; header-only 'i' numbers therefore get EINVAL
   on a LAN interface.

| 'i' n | name | rule |
|---|---|---|
| 13, 15, 18, 21 | OSIOCGIF{ADDR,DSTADDR,BRDADDR,NETMASK} | as 33/34/35/37, returned in the 4.3 osockaddr form |
| 14 | SIOCSIFDSTADDR | needs IFF_POINTOPOINT, else EINVAL |
| 16 / 17 | SIOCSIFFLAGS / SIOCGIFFLAGS | settable mask **FF1CF5ADh**; up/down runs if_up/if_down |
| 23 / 24 | SIOCGIFMETRIC / SIOCSIFMETRIC | the interface's metric (set also on its parent) |
| 30/31/32 | SIOCSARP / SIOCGARP / SIOCDARP | `arp_pa` family must be 2 and `arp_ha` family 0, else **EAFNOSUPPORT (47)**; G/DARP of a missing entry -> **ENXIO (6)** |
| 33 | SIOCGIFADDR | no address -> **EADDRNOTAVAIL (49)** |
| 34 | SIOCGIFDSTADDR | no address -> 49; then IFF_POINTOPOINT clear -> **EINVAL** |
| 35 | SIOCGIFBRDADDR | no address -> 49; needs IFF_BROADCAST or IFF_POINTOPOINT, else EINVAL |
| 37 | SIOCGIFNETMASK | no address -> 49 |
| 40-43 | SIOCSIF802_3 / NO802_3 / NOREDIR / YESREDIR | flag bits; 802_3 sets MTU 1492, NO802_3 1500 |
| 45 | SIOCSIFMTU | **256 <= mtu <= 17800**, else EINVAL; stored, DEFMTU cleared, the interface handler's answer ignored - so an unbound slot (lan1 on a one-NIC system) answers 0 too [OBS; OBS-RE: AFINETK.SYS ifioctl] |
| 49/50 | SIOCSARP_TR / SIOCGARP_TR | `struct arpreq_tr` [DOC-IBM `H/NET/if_arp.h:96`]: rcf at +24h, rseg at +26h; family checks as 30-32 |
| 51/52 | SIOCADDMULTI / DELMULTI | LAN answers 0 |
| 61/62 | SIOCMULTISBC / SFA | the interface's MAC type must be 1 or 100h, else **EACCES (13)**: a bound Ethernet lan0 answers **0**; lo and an unbound slot answer EACCES [OBS] |
| 63 / 64 | SIOCAIFADDR / SIOCDIFADDR | in_control |
| 70 | SIOCGUNIT | writes one dword at +14h = (unit of the last SLIP packet input) + 1, **-1 if none**, whatever the name [OBS: FF FF FF FF] |
| 75 | SIOCGIFVALID | lan0-lan7: 0 when an adapter is in the slot (up or down), **EPERM** when none is (section 14.1); `lo` EINVAL; any other name (lan8, `LAN0`, `lan00`, empty) ENXIO; a length under the ifreq EINVAL, checked first; nothing written back [OBS] |
| 76 | SIOCGIFBOUND | `struct bndreq {short bindings; short bound;}` [DOC-IBM `H/SYS/ioctlos2.h:26`]; always 0 (section 14.1) |
| 77 | SIOCSIFRUNNINGBLK | the interface type must be 1 with no parent, else EOPNOTSUPP |
| 150/151, 200-202 | extended flags, backup interfaces | |
| 156 | SIOCARP | the int is an IPv4 address in network order; sends one broadcast ARP request for it, **sender = the address of the interface whose subnet holds it, else 0.0.0.0**; **rc 0** while at least one lan interface is up, running and ARP-capable, else **ENXIO (6)** [OBS-RE: AFINETK.SYS SIOCARP], nothing written back (the answer arrives in the ARP table) [OBS] |

**Measured details of the address setters** [OBS, a lan0-only clone, the sequence DHCPCD drives]:
- **SIOCSIFADDR 0.0.0.0** leaves the interface with address 0.0.0.0, **still UP** (flags stay 8843h),
  its netmask unchanged; its broadcast is recomputed (0.0.0.255, returned with `sa_len` 0) until
  SIOCSIFBRDADDR sets one (then `sa_len` 16); the interface route becomes `0 / mask`; **the default
  route survives**.
- **SIOCSIFADDR of a real address on a DOWN interface brings it UP** (8842h -> 8843h) and restores its
  subnet route. **SIOCAIFADDR does too, but only for a new AF_INET address or a supplied mask** - which
  is how IFCONFIG's plain `ifconfig lan0 <addr> netmask <m>` (no `up`; its delete comes first, so the
  address is new) brings an interface UP; measured on a clone, a down lan0 (8842h) and an unconfigured
  one at boot both read UP and RUNNING after it [OBS]. In AFINETK's `in_control` the two commands share
  the interface-address allocation, then split; SIOCSIFADDR always runs the interface's address init
  (which brings it UP), SIOCAIFADDR runs it only when `ifra_addr`'s family is AF_INET **and** either
  no address on the interface equals it, or `ifra_mask.sa_len` is non-zero, or the interface is
  point-to-point with an AF_INET `ifra_dstaddr` [OBS-RE: AFINETK.SYS in_control's second 'i' table].
  So a repeated SIOCAIFADDR of the interface's own address with no mask does not bring it UP.
- A broadcast address's `sa_len` is whatever its last writer stored: SIOCSIFBRDADDR stores the caller's
  sockaddr as given, SIOCAIFADDR's computed one is 16, and the address init writes only the address
  (the `sa_len` kept) [OBS-RE: AFINETK.SYS in_control, in_ifinit] - DHCPCD sets its broadcast with
  `sa_len` 0, which is why a DHCP-configured lan0 returns 0; a
  netmask comes back with the BSD trimmed length (**`sa_len` 7 for 255.255.255.0**).
- A DHCP-configured lan0 reads flags **8843h** (UP and RUNNING among them).
- **SIOCSIFRUNNINGBLK** (77) answers **EOPNOTSUPP (45) at once on lan0 and lo**, ENXIO for an unknown
  name (token ring only, as `tcppr` says); DHCPCD's adapter-change thread ends on the error.
- **Deleting an interface's last address takes it DOWN** (IFF_UP cleared; RUNNING and the routes
  kept): SIOCDIFADDR or SIOCAIFADDR on an UP interface holding exactly one address, when the request's
  address is 0 or equals it. Deleting an alias, or the primary while an alias remains, leaves it UP;
  SIOCDIFADDR with address 0 answers EADDRNOTAVAIL, keeps the address, and still takes it DOWN
  [OBS: a template clone; OBS-RE: AFINETK.SYS in_control, before the address lookup]. On lo, a
  SIOCAIFADDR of its existing address clears UP and sets it again in the same call, answering 0
  [OBS-RE].
- **SIOCSIFNETMASK keeps the old subnet number for the broadcast**: on 192.168.1.172/24, setting
  255.255.255.192 gives broadcast 192.168.1.63, not .191 [OBS]. **SIOCSIFNETMASK or SIOCSIFDSTADDR on
  an interface with no address** creates an empty one (address 0); SIOCSIFBRDADDR with no address
  answers EADDRNOTAVAIL, and EINVAL without IFF_BROADCAST [OBS-RE: AFINETK.SYS in_control].
- **The classful masks** for a zero mask: A 255.0.0.0, B 255.255.0.0, and C, D and E all 255.255.255.0;
  the computed broadcast is the subnet with the host bits set [OBS; OBS-RE: AFINETK.SYS in_ifinit].
- **SIOCAIFADDR with an all-zero mask (`sa_len` 0) takes the classful mask**; IFCONFIG never fills the
  mask or broadcast unless given.
- **IFCONFIG's non-alias address set sends SIOCDIFADDR with an all-zero address first** (deleting the
  primary; EADDRNOTAVAIL ignored), then SIOCAIFADDR; on an IFF_LOOPBACK interface the delete is
  dropped [OBS-RE: IFCONFIG.EXE; OBS].

### 10.4 Group 'n' (statistics) on AF_INET sockets

[OBS-RE; layouts marked OBS were confirmed byte for byte against captures]

| cmd | name | rule |
|---|---|---|
| 6E29-2B, 2F, 36 ('n' 41-43, 47, 54) | SIOSTATTCP/UDP/IP/ICMP/IGMP | copy of the stats struct, whole (F0h, 24h, 60h, C0h, 24h bytes - icmpstat as the Toolkit header lays it out with `MIB` defined); **`len` and the pointer not checked**; rc 0 |
| 6EF1-F3, F7, FE ('n' 241-243, 247, 254) | the Z twins | **zero the stack's own struct and write nothing to the caller**; rc 0 (NETSTAT's undocumented `-z` sends them) |
| 6E2C ('n' 44) | **SIOSTATSO** | 10.4.1 |
| 6E2D ('n' 45) | SIOSTATRT | 10.4.5 |
| 6E2E / 6E37 | SIOFLUSHRT / SIOFLUSHRTIFP | 10.4.3 |
| 6E30 / 6E33 ('n' 48/51) | SIOSTATIF / SIOSTATIF42 | u16 count at +0, slot *k* at **+2 + 111k**, written only where the interface index exists (so bytes 2-3 are slot 0's); contents 10.4.4 |
| 6E31 ('n' 49) | **SIOSTATAT** | 10.4.2 |
| 6E32 ('n' 50) | SIOSTATARP | 10.4.5 |
| 6E34 / 6E35 ('n' 52/53) | SIOSTATCNTRT / CNTAT | the route count / ARP entry count **added to** the caller's dword - it is not zeroed first, and SOCKETSK stores no length there for these; `len` not read |
| other 'n' | | EOPNOTSUPP (45) |

**10.4.1 SIOSTATSO** [OBS-RE; OBS]: +0 u32 count; records from +4, **26 bytes each**: +0 u16 socket
number (**0 for a socket with no descriptor**), +2 not written, +4 u16 so_type, +6 foreign port, +8
local port (both network order), +10 u16 TCP state (0 unless a TCP socket with a tcpcb; NETSTAT names 0-10 CLOSED, LISTEN, SYN_SENT, SYN_RCVED,
ESTABLISH, CLOSE_WAIT, FIN_WAIT_1, CLOSING, LAST_ACK, FIN_WAIT_2, TIME_WAIT - its state-name table, in order),
+12 foreign address, +16 local address (network order), +20 u16 `so_options`, **+22 u16 highest
listen-queue length reached** (NETSTAT -l "MAX QUEUED"; its writer was not found - meaning from the
measurement and NETSTAT's label [INF]), **+24 u16 connections refused because the listen queue was
full** ("OVER QUEUED"; incremented only at the queue-full refusal, BSD rule `q0len + qlen >
3*qlimit/2`). Walks: every AF_INET socket in the shared socket hash (PF_ROUTE skipped; ascending
number in practice, hash `s mod 4096` order above 4095 [OBS-RE]), then every PCB whose socket has
number 0 (unaccepted connections, closed sockets in TIME_WAIT), then a half-open table [INF]. The
socket the call is issued on is listed. `max = len / 26` from SOCKETSK's stored dword; **max 0 (len
4-25) -> ENOMEM (12)**; otherwise up to max records (**the 4-byte header is not counted**: up to 4
bytes past len), rc 0, no "too small" error.

**10.4.2 SIOSTATAT** [OBS-RE; OBS]: +0 u16 count; records from +2, **14 bytes**, unaligned: +0 IP
address (network order), +4 u16 interface number (**lanN -> N, lo -> 9**), +6 u32 **netmask in host
order**, +10 broadcast (lo: 127.0.0.1). One record per address (aliases included) in the stack's address
list order. **Only the low byte of `len` counts** (0 means 1024); records = `max(1, limit / 14)`; no
error exit.

**10.4.3 SIOFLUSHRTIFP / SIOFLUSHRT** [OBS-RE: DHCPCD; OBS]: SIOFLUSHRTIFP takes an interface name in
the data (DHCPCD passes `lan0` with len 4, no NUL; a 16-byte NUL-padded name works the same) and deletes
**every route through that interface** - gateway, host, static, the default and the interface's own
subnet route - answering **rc 0 even when nothing was there**, and **EINVAL for an unknown name**.
SIOFLUSHRT **ignores its long** (DHCPCD passes an uninitialised one) and empties the whole table, rc 0.
Re-adding an interface address recreates its subnet route; the default route must be re-added.

**10.4.4 SIOSTATIF slot contents** [OBS, lan0 and lo]: `ifNumber` = the interfaces written; `iftIndex`
= N of `lanN` and the slot index, **lo = 9**; **`iftDescr` = the RFC 1213 ifType name**
(`Ethernet-Csmacd`, `Software Loopback`; 45 bytes copied from a packed table, so bytes after the NUL are
the next names); **`iftType` 6 / 24**; mtu 1500 / 1536; lan0 the NIC MAC, **lo six zero bytes**;
**`iftOperStatus` 1 for lan0, 0 for lo**; speed 10 000 000 / 0; **`iftLastChange` 0**; the counters
are live (lo counts only output). Length 0-3 -> EINVAL (TCPIP32); 4 and up succeed.

**10.4.5 SIOSTATRT and SIOSTATARP** [OBS-RE: AFINETK.SYS's arms]: both take their limit L from the dword
SOCKETSK stored at the start of the data. **SIOSTATRT**: L 0 means 8004h (the size of the Toolkit's
`struct rtentries`, `H/NET/route.h`); max = (L - 4) / 50h, and max 0 writes the 4-byte header as zeros;
otherwise one record per route, each a 64-byte `ortentry` (`route.h`) **followed by the interface
name with its NUL** - so the stride varies and 50h is a per-record budget, not the record size - then
the header, u16 host-route count and u16 network-route count. rc 0 always. **SIOSTATARP**: max = L /
2Ch; 0 writes nothing (rc 0); otherwise 2Ch-byte records from **+0, no header and no count** (the
first record overwrites the stored length); rc 0 always. Several record fields (`metric1`'s source,
the 4 bytes past `oarptab`, the flag values) are not established.

**Other groups**: 'f' 120 FIONSTATUS (4 u16: a tcpcb word, t_state, so_snd and so_rcv cc); 'f' 121,
123, 124, 128, 's' 0-3, 's' 11-13 -> EOPNOTSUPP on AF_INET; **'t' 1/2 SIOCSMSL / SIOCGMSL** on TCP
sockets only (stored as value x 2, read back / 2; other 't' -> EINVAL; on UDP/raw -> 45) [OBS-RE].

### 10.5 Group 'r' and routes

'r' 10/11 SIOCADDRT / SIOCDELRT (`rtioctl`): **no family check** - it overwrites both sockaddrs in the
caller's ortentry (dst at +4, gateway at +14h) with `sa_len 16, sa_family 2` before use; a classful
default mask when none is given; **any other 'r' -> EINVAL** [OBS-RE]. A duplicate add answers 0
silently (the routing socket's RTM_ADD answers EEXIST); a legacy delete that matches nothing also
answers 0 [OBS].

**Gateway 255.255.255.255** (DHCPCD's temporary clash-check route) is installed as an ordinary gateway
route (UGP), and the interface is chosen by this rule, fitted to every measured case - the handler was
not read [OBS; INF on the rule's shape]: (1) if a route covers 255.255.255.255 (a default route counts),
the new route goes on that route's interface, any `dst` accepted, classful-masked; (2) otherwise the
interface whose subnet contains `dst`, with that interface's mask (an interface at 0.0.0.0/24 accepts
0.0.0.x); (3) otherwise **nothing is installed and the call still returns 0**. It never chooses lo and
never treats 255.255.255.255 as "the interface with this broadcast address". The order of steps 1 and 2
was not separable with one interface.

---

## 11. Socket options

### 11.1 SOL_SOCKET (FFFFh), in SOCKETSK for every family

[OBS-RE; OBS where marked]

- set: the optval must be readable; **optlen >= 237 -> EINVAL**; level != FFFFh -> the protocol's
  `pr_ctloutput`, or **ENOPROTOOPT (42)** if it has none (AF_OS2, PF_ROUTE).
- get: `*optlen` is read **as a u16; 0 -> EINVAL** before the option is looked up; the copy is
  `min(*optlen, value length)` and **`*optlen` is written back as a dword** = the bytes copied; on an
  error it is untouched [OBS].

| option | set | get |
|---|---|---|
| 1 DEBUG, 4 REUSEADDR, 8 KEEPALIVE, 10h DONTROUTE, 20h BROADCAST, 40h USELOOPBACK, 100h OOBINLINE, **200h L_BROADCAST** | **optlen exactly 4** (< 4 or > 4 -> EINVAL) [OBS: optlen 8 -> 10022] | **the bit value** (`so_options & opt`: 20h for BROADCAST, 200h for L_BROADCAST), not 1 [OBS] |
| 1000h REUSEPORT | settable | **ENOPROTOOPT (42)** [OBS], although `tcppr` lists it |
| 2 ACCEPTCONN | 42 | **42** [OBS], although `tcppr` lists it |
| 400h, 800h (RCV/SND_SHUTDOWN) | 42 | bit value |
| 80h LINGER | optlen 8; `so_linger = l_linger`, bit from `l_onoff` | 8 bytes, **`l_onoff = 80h`** (not 1) [OBS] |
| 1001h SNDBUF / 1002h RCVBUF | optlen 4; `sbreserve`: **`cc < 246724`**, else ENOBUFS (55) [OBS: 246723 ok, 246724 10055; 0 accepted] | `sb_hiwat` |
| 1003h / 1004h LOWAT | optlen 4 | |
| 1005h / 1006h TIMEO | optlen >= 8, timeval -> ms | timeval |
| 1007h ERROR | 42 | `so_error`, **then cleared** |
| 1008h TYPE | 42 | `so_type` |
| **1010h OPTIONS** | 42 | **the whole `so_options`** [OBS: 1088h] |
| any other | 42 | 42 |

### 11.2 IPPROTO_IP (0), AF_INET sockets

[OBS-RE]
- on UDP and raw sockets the level must be 0, else EINVAL (TCP passes non-6 levels here).
- options: 1 IP_OPTIONS and 13 IP_RETOPTS; 2-6 the multicast set; 8 IP_TOS; 9 IP_TTL; 10-12 and 14
  (RECVTRRI) receive flags; anything else -> 42. **Set needs exactly 4 bytes for 8-14**; get returns 4.
- **IP_OPTIONS is 4.4BSD's `ip_pcbopts`**: set takes the bare options (length a multiple of 4, 0
  clears); the driver prepends a zeroed 4-byte first-hop slot and, for LSRR/SSRR, moves the option's
  first address into it; options at most 40 bytes; any violation -> EINVAL. **Get returns the stored
  form: the first-hop slot (0.0.0.0 unless a source route) then the options, length = set length +
  4**, truncated to `*optlen`. IP_RETOPTS the same.
- raw sockets: **7 IP_HDRINCL** (len >= 4); 100-107 (MRT_*) and anything > 99 -> 45. An IP_HDRINCL
  send requires `ip_len <= len` (else EMSGSIZE); `ip_len` is used verbatim (host order in, converted to
  network order), all `len` bytes are transmitted, and the stack fills `ip_id` and `ip_sum` [OBS].

### 11.3 IPPROTO_TCP (6), TCP sockets

[OBS-RE; OBS]
- **no PCB -> ECONNRESET (54) for every option, IPPROTO_IP included** (the test precedes the level
  dispatch). A TCP socket loses its PCB at `tcp_close`: RST received (a refused connect, a reset),
  connect or keepalive timeout, the end of TIME_WAIT, and **shutdown of a listener**; the socket stays
  descriptor-held. SOL_SOCKET options still work. UDP/raw keep their PCB until soclose [OBS].
- options 1 NODELAY, 2 MAXSEG (set only lowers), **3 TCP_MSL**, **4 TCP_TIMESTMP**, **5
  TCP_WINSCALE**, 6 CC; 0 or > 6 -> 42.
- **TCP_MSL** [DOC-IBM `tcppr` getsockopt/setsockopt IPPROTO_TCP]: per socket, seconds; a fresh socket
  reads the global MSL (30); set 0 or -1 is **silently ignored**; values are stored modulo 16384;
  optlen < 4 -> EINVAL; UDP/raw -> EINVAL. TIME_WAIT lasts about **2 x MSL, never less than about 10
  s** [OBS].
- **TCP_TIMESTMP / TCP_WINSCALE get return the internal flag bit** - 80h / 20h - not 1; WINSCALE is on
  (20h) on a fresh socket, TIMESTMP off; UDP -> EINVAL [OBS].
- **TIMESTMP, WINSCALE and CC sets answer EACCES (13) once the connection is past LISTEN** (SYN_SENT,
  ESTABLISHED, CLOSE_WAIT and the closing states), whatever the optlen; on a fresh socket an optlen
  under 4 answers EINVAL **and still applies the flag** from the given bytes. **Setting TCP_CC also
  sets or clears SO_TTCP (2000h) in so_options**, which SO_OPTIONS (1010h) then reports [OBS;
  OBS-RE: AFINETK.SYS tcp_ctloutput].

### 11.4 What an accepted socket and a buffer-size change carry [OBS; OBS-RE]

- **An accepted socket takes the listener's so_options flags and SO_LINGER, and nothing else**: its
  SO_SNDTIMEO/SO_RCVTIMEO read 0, its low-water marks 4096 and 1, IP_TTL 64 and IP_TOS 0, whatever the
  listener had set [OBS: a template clone]. (A static reading that has sonewconn copying the timeouts
  is contradicted by that measurement.)
- **SO_SNDBUF / SO_RCVBUF clamp the matching low-water mark to the new size, compared unsigned**:
  SNDLOWAT 3000 then SNDBUF 1024 reads SNDLOWAT 1024; SNDBUF 0 reads 0; a low-water mark of -1 is
  clamped to the new size [OBS; OBS-RE: SOCKETSK.SYS sbreserve].

---

## 12. sysctl and the routing socket

### 12.1 SOCKETSK's front end (gate 5Bh)

[OBS-RE; OBS]
- `namelen` must be 2..12, else EINVAL; bad pointers -> EFAULT.
- **The result slot = `*oldlenp` after the call**, and `TCPIP32`'s `sysctl` returns it to the program;
  oldlenp NULL -> 0 (the handler still runs, a set via newp takes effect) [OBS]. oldp non-NULL with
  oldlenp NULL dereferences NULL in ring 0 [OBS-RE; not run]. `name` is verified for read, `oldlenp`,
  `oldp` **and `newp` for write** [OBS-RE: SOCKETSK.SYS 0x320dd]. The protosw search **skips a matching
  protosw with no pr_sysctl** and goes on to the next (IP's sysctl sits on AFINETK's type-0 entry).
- `name[0]`: **1 CTL_KERN** (namelen >= 4; `name[1] == 0` -> 0; `name[3] == 70` a float version; else
  42 - KERN_HOSTNAME, KERN_HOSTID, KERN_MAXFILES are header-only); **4 CTL_NET** `{4, family, protocol,
  ...}` -> that family's protosw with `pr_protocol == name[2]` and a `pr_sysctl`, called with name+3;
  none -> **42**; **9 CTL_OS2** `{9, family, protocol, x, ...}` (x = 1 SOCKETSK's own, oldp needs
  `*oldlenp == 64`; else as CTL_NET); anything else -> **EOPNOTSUPP (45)**.

### 12.2 AFINETK's pr_sysctl names (after `{4|9, 2, proto}`)

[OBS-RE]

| proto | names | else |
|---|---|---|
| 0 IP | 1 IPCTL_FORWARDING, 2 IPCTL_SENDREDIRECTS; 40 IPCTL_INETCFG; 41 IPCTL_INETVER | 45; wrong namelen -> ENOTDIR (20) |
| 1 ICMP | 1-3 | 42 |
| 6 TCP | 1, 2, 3, 6 (6 = INETCFG); 4 and 5 -> 42 [OBS] | 42 |
| 17 UDP | 1 CHECKSUM, 2 STATS, 31 INETCFG | 42 |
| raw, 2, 255 | none | 42 |
| AF_OS2 `{4\|9, 1, 0, ...}` | AFOS2 has a pr_sysctl on a third, type-0 protosw: **61 LIPCCTL_INETVER** (the 12-byte version), **60 LIPCCTL_INETCFG** with knobs 62-65 (its socket sizes) [OBS; OBS-RE: AFOS2.SYS] | 45; wrong namelen -> 20; protocol 1/2 -> 42 |
| route `{4, 39, 0, ...}` | namelen must be 3; **NET_RT_DUMP 1, NET_RT_FLAGS 2, NET_RT_IFLIST 3**; newp non-NULL -> EPERM | EINVAL |

The INETCFG sub-names are `INETCFG.EXE`'s knobs, header names in `H/NETINET/tcp_var.h`, `udp_var.h`,
`ip_var.h`, `icmp_var.h` [DOC-IBM]; accepted: 4, 7-19, 32-34, 42-48, 50, 74; the rest of 0-32h ->
EINVAL [OBS-RE]. Each knob's value layout is not read.

**Route records** [OBS-RE: AFINETK.SYS rt_msg2, sysctl_dumpentry; OBS]: the size query answers the size
needed x 11/10; a record whose header or any sockaddr does not fit the remaining buffer exactly has
**its msglen, version and type (bytes 0-3) left unwritten**, and IBM keeps writing record headers past
the end of a short buffer while reporting success; `rtm_inits` and the name past its NUL are never
written; in NET_RT_FLAGS each record's flags are a per-entry byte, not the route's RTF bits; an ARP
entry's gateway is an AF_LINK sockaddr with name length 3 and the MAC after it.

### 12.3 Routing socket messages (PF_ROUTE output)

[OBS-RE]
- `rtm_version` must be **4**, else **EPROTONOSUPPORT (43)**; msglen < 112 or inconsistent -> EINVAL.
- `rtm_type` 1 RTM_ADD, 2 RTM_DELETE, 4 RTM_GET handled (3 RTM_CHANGE and 8 RTM_LOCK located); **0,
  5-7, > 8 -> EOPNOTSUPP (45)**. RTM_ADD with flag 400h looks up the named interface first; a miss ->
  ENXIO.
- A PF_ROUTE socket has no `pr_ctloutput` (non-SOL_SOCKET options -> 42) and answers PRU_CONTROL with
  45. Its buffers default to 8192/8192 [OBS].
- In NET_RT dump records ARP entries carry the old ARP `ATF_*` bits in `rtm_flags` (8 published, 4
  permanent), the OS/2-only 16-byte `rtm_name` holds the interface name, and `rmx_expire` is printed by
  `ARP -a` as minutes [OBS-RE].
- **The answer to a write** [OBS; OBS-RE: AFINETK.SYS route_output]: a short message or one whose
  `rtm_msglen` differs from the write length -> EINVAL with nothing delivered; otherwise every routing
  socket gets a copy (filtered by the protocol given to `socket(39, 3, p)`; with SO_USELOOPBACK off
  the writer is skipped, and nothing is delivered if it is the only routing socket; a copy that does
  not fit the receive buffer is dropped). RTM_ADD/CHANGE/LOCK return the message with RTF_DONE;
  DELETE and GET return the route's own key, flags, metrics and mask (interface and `rtm_index` only
  when asked). **`rtm_pid` is never filled in** - the writer's value comes back as written. Each copy
  is **36 bytes longer than `rtm_msglen`** (stale kernel bytes); FIONREAD counts 2 bytes more per
  message. A message of 236 bytes or more reaches a ring-0 breakpoint in AFINETK [OBS-RE; not run].
- **What the stack announces** [OBS]: adding an address gives RTM_NEWADDR then RTM_ADD, deleting it
  RTM_DELETE then RTM_DELADDR (also for SIOCSIFADDR/SIOCSIFNETMASK, which remove and re-add the
  address's route); RTM_LOSING about 70 s into an unanswered TCP connect; RTM_REDIRECT for an ICMP
  redirect. **RTM_IFINFO** comes from interface up/down inside SIOCSIFFLAGS, *before* the new flag word
  is stored, so it carries the old flags with only IFF_UP changed [OBS; OBS-RE]. SIOCADDRT/SIOCDELRT,
  the route flushes and ARP's own entries announce nothing.
- **Interface index**: routing messages, the NET_RT dump and IFLIST records and SIOCGIFCONF number the
  interfaces lan0 = 1, lan1-lan7 = 2-8, lo = 9; only SIOSTATIF and SIOSTATAT use lan0 = 0, lo = 9 [OBS].

---

## 13. AFINET$ and AFOS2$ IOCtl functions

### 13.1 Dispatch

[OBS-RE]
- Strategy looks only at the command byte (00h INIT, 0Dh/0Eh DONE, 10h IOCtl, 1Fh INIT_COMPLETE,
  anything else 8103h). For IOCtl the only 16-bit test is the word FA0Bh (section 3).
- Everything else goes to the 32-bit dispatcher, which converts the parm and data pointers with
  `KernSelToFlat` (no VerifyAccess, **no length check**), answers **8103h if not initialized** (section
  4.3), then **switches on the function byte alone - the category byte is never read**, so function
  4Ah under any category is SETINET.

| fn | name | what it does |
|---|---|---|
| 4Ah | SETINET | 13.2 |
| 4Bh | GETINET | 13.2 |
| 5Ah | | no-op, DONE (never issued by CNTRL) |
| 5Fh | SNACKETS | sub-dispatcher on `parm[0]` (about 48 sub-functions; SX, SXMAP, SXSTOP, SXTRACE, GWSTAT, PGWSTAT, PROUTE); sub-functions not read |
| 60h | DEBUG | 13.4 |
| 63h | | the watchdog, never returns (section 4.4) |
| 65h | IFTIMER | 13.5 |
| 67h | LOINPUT | the loopback input loop; no shipped caller |
| 68h | GETVARS | writes 14 ring-0 pointers (in_ifaddr list, lo's queue and ifnet, the ifnet list ...) for add-ons [INF] |
| 6Dh | FORWARD | `sysctl(IP.FORWARDING, new = 4-byte parm)` (IPGATE.EXE) |
| 7Ah | | no-op, DONE |
| 7Bh | ISFORWARD | `sysctl(IP.FORWARDING)` -> parm |
| 7Eh | STARTTRACE | once allocates a 31 000-byte buffer (`MAXTRACEBYTES`, `H/genio.h:229` [DOC-IBM]); parm[0] 0 or -1; tracing on |
| 7Fh | GETTRACE | tracing: parm[1] = byte count, buffer copied, parm[2] = 0; else parm[2] = -1 |
| C0h-C6h | the SLIP set | |
| 62h, 6Ah-6Ch, others | | **8103h** |

No shipped binary issues 7Eh, 7Fh or 67h (byte census of every MPTN/IBMCOM binary naming `AFINET$`)
[OBS-RE].

### 13.2 SETINET / GETINET (4Ah / 4Bh): TCP keepalive

Codes: **14h ICFG_SETKEEPALIVE, 15h ICFG_GETKEEPALIVE** [DOC-IBM `H/NETINET/tcp_var.h:139-140`];
the parm is `struct inetcfg_ctl` [DOC-IBM `H/SYS/sysctl.h:130`] read as dwords `[0]` code, `[1]`
value, plus a result dword `[6]` (offset 18h) [OBS-RE]. Function numbers: `CALL_SETINET`/`CALL_GETINET`
[DOC-IBM `H/genio.h:90-91`].

[OBS-RE]
- **Both write `parm[6] = 0` first**; a code other than 14h (set) / 15h (get) does nothing else and
  answers DONE. No length check: a short parm is read past its end.
- The stack-wide globals count **500 ms ticks**: keepcnt **8**, keepidle **14400** (2 h), keepintvl
  **150** (75 s), maxidle = keepcnt x keepintvl. 7800 s - the cap and the default - is 2 h idle + 8 x
  75 s of probes.
- **SETINET** (value v in seconds; 0 means 7800; **> 7800 -> `parm[6] = 1`**, nothing changed):
  - if `2v > (maxidle + 150) / 2`: keepintvl = 150, keepidle = 2v - maxidle;
  - otherwise keepintvl = `2v / (keepcnt * 3)` (minimum 2), maxidle = keepcnt x keepintvl, keepidle =
    2v - maxidle;
  - if keepidle < 1: maxidle = 2v - 2, keepidle = 2.
- **GETINET**: `[1]` = `(keepidle + maxidle) / 2` seconds, `[2]` = 7800 (max), `[3]` = 7800 (default),
  `[4]` = 0, `[6]` = 0.
- The INETCFG sysctl handler has the same computation for one of its sub-codes.

### 13.3 The keepalive scope

The four globals are stack-wide: every TCP connection's timer reads them [OBS-RE]. INETCFG's other
knobs go through the INETCFG sysctl (section 12.2), not these IOCtls.

### 13.4 60h DEBUG and the duplicate-address test

**The producer** - AFINETK's ARP input (BSD `in_arpinput` shape) [OBS-RE]:
1. it walks the **whole in_ifaddr list**; for every address **on the receiving interface**: equal to the
   ARP **sender IP** -> duplicate; equal to the target IP -> "for us". **Every address on that interface
   counts**, not just the primary; addresses on other interfaces do not; the target IP plays no part in
   the duplicate test;
2. drops first: **sender MAC == the interface's own MAC** (its own ARPs, gratuitous ones included) and
   sender MAC = broadcast;
3. on a duplicate (requests and replies alike, before the op is looked at): on a token-ring interface it
   also re-compares the bit-reversed sender MAC with its own; drops if the matching address is 0
   (so a 0.0.0.0 probe never counts [INF]); otherwise **queues the popup text** and, **for a request
   (op 1), answers it with its own MAC for that address** (defending it). **The sender's ARP entry is
   not updated.**

**The queue**: at most **39 slots of 80 bytes**; more are dropped. One duplicate queues these 7
strings, the last with "wake":

| # | string |
|---|---|
| 1 | `7150` (message 1BEEh in decimal) |
| 2 | the interface name, e.g. `lan0` |
| 3 | `7151` |
| 4 | the address, **each byte as 3 zero-padded decimal digits, dot-separated**, e.g. `192.168.001.005` |
| 5 | `7152` |
| 6 | the sender's hardware address as **12 uppercase hex digits, no separators**, e.g. `0800270DBA12` |
| 7 | `\n` |

**The reader, 60h**: sleeps until woken, then copies **every queued string into the parm,
NUL-terminated and packed**, and resets the count; **it does not look at the parm length** (CNTRL
passes 512; 39 slots could need 3120 bytes) [OBS-RE]. CNTRL replaces 7150-7152 with TCPMRI texts 1BEEh-1BF0h
("Duplicate IP Address detected on ", " IP Address= ", " MAC Address= ") and shows a VIO popup
(VioPopUp, "Press any key to continue", KbdCharIn) [OBS-RE].

### 13.5 65h IFTIMER: ARP ageing

Each call ages every ARP entry that is in use and not permanent, freeing complete and incomplete
entries at their own tick limits [OBS-RE]. **It is driven only by CNTRL's main thread every 60 s:
without CNTRL, ARP entries never expire.** The limits' values were not read.

### 13.6 AFOS2$

IOCtl category 0Bh only: **60h, 62h, 68h -> DONE, no work**, at any time; anything else 8103h [OBS-RE].

---

## 14. Interfaces

### 14.1 The eight fixed lan slots

- **The trap**: expecting one interface per installed adapter.
- **The fact** [OBS-RE; OBS]: AFINETK's LAN attach, run from its domain init, is a loop of exactly
  **8**: names `lan0`...`lan7` from a static table, ifnets from a static 8-entry array (flags **3C2Ah**,
  unit i), each passed to `if_attach`. Nothing reads a count from PROTOCOL.INI, the configuration or
  `DEVICE=` here - **all eight always exist**. PROTOCOL.INI decides only how many are **bound**, filled
  from lan0 upward by the NDIS bind callback. The unbound ones stay placeholders: **flags 3C2Ah, a zero
  MAC in SIOCGIFCONF, SIOCGIFVALID -> EPERM**; SIOCSIFMTU on one answers 0 (section 10.3). A ninth adapter has no slot.
- **SIOCGIFBOUND** returns `{bindings, bound}`: `bindings` is counted once at INIT during the PROTMAN
  registration (the adapters TCP/IP's PROTOCOL.INI `BINDINGS=` lists [INF]); `bound` is incremented by
  the NDIS bind callback per MAC bound; rc always 0 [OBS: `01 00 01 00` with one NIC].
  **INETWAIT.EXE** (run at boot by MPTSTART.CMD) polls it: `bindings <= bound` (signed) -> exit 0;
  otherwise it sleeps with `os2_select` on an idle UDP socket (default 10 000 ms x 3 retries) and on
  timeout prints "inetwait.exe timed out" and exits with printf's return (24 [INF]). An ioctl failure
  also exits 0 [OBS-RE; OBS for the success path].
- **The tell**: `lan1`-`lan7` in IFCONFIG/NETSTAT output on a one-NIC machine are normal.

### 14.2 lo and the interface numbers

`lo` (if_type 24) is attached like the lan slots, **after** them: in the ifnet list lan0-lan7 come
first (indexes 1-8), then lo (index 9) [OBS]. SIOSTATAT reports lanN as N and lo as 9 (section
10.4.2).

### 14.3 SIOCGIFCONF entries

`struct ifconf {long ifc_len; union {caddr_t buf; struct ifreq *req;}}` [DOC-IBM `H/NET/if.h:247-255`].
Common rules [OBS-RE; OBS]: interfaces in ifnet list order, addresses in each interface's list order;
each entry starts with `ifr_name[16]` (at most 15 characters, NUL-terminated); entries are never split
(the walk stops when fewer than 32 bytes remain); **`ifc_len` on return = bytes used**; `ifc_len < 32`
-> 0; **rc always 0**.

- **36 SIOCGIFCONF**: one entry per address, the sockaddr as stored; `sa_len <= 16` -> 32 bytes, larger
  (`sockaddr_dl`) -> **16 + sa_len**. **Every interface's first address is its AF_LINK one** (BSD 4.4
  `if_attach`): `14 12 <index> 00 06 05 06 00 "lanN" <MAC>` (len 20, family 18, type 6, nlen 5 counting
  a NUL, alen 6) then its AF_INET addresses. Measured with one bound NIC: lan0 AF_LINK, lan0 AF_INET,
  lan1-lan7 AF_LINK only with a zero MAC, then `lo` AF_LINK (index 9, type 24, nlen 3, alen 0) and lo
  127.0.0.1; ifc_len 388 [OBS].
- **20 OSIOCGIFCONF** (4.3 form, osockaddr `{u16 family, 14 bytes}`): **the first 32-byte slot is
  reserved for the interface whose name begins "lo"** and holds lo's 127.0.0.1 (zero if the buffer
  fills first); for each other interface, one entry per address after its AF_LINK one, or one entry
  with a zeroed address if it has none. Measured: lo, lan0, then lan1-lan7 zeroed; ifc_len 288 [OBS].

### 14.4 The host ID

Gate 59h writes **the byte-swapped value of one SOCKETSK global** through the caller's pointer (not
writable -> EFAULT): the global holds an address in network order, the caller receives it in host order.
Its static initial value is **FFFFFFFFh**, `tcppr`'s "no primary interface" answer [DOC-IBM `tcppr`
gethostid; OBS-RE]. **By default the host ID is lan0's IPv4 address** [OBS]. SIOCSHOSTID (730Ah,
`H/SYS/ioctlos2.h:33` [DOC-IBM]) stores the caller's 4 bytes verbatim, after an EFAULT check, and changes
what 59h answers at once; nothing persists it [OBS-RE]. Which code copies lan0's address into the
global is not established (AFINETK holds the global's address through `PDDBuffer.hostid`).

### 14.5 Raw receive format

On an AF_INET raw socket **the IP header is delivered** before the payload, whether or not IP_HDRINCL
is set (contrary to `tcppr`'s setsockopt page); **`ip_len` is the payload length excluding the header,
in host order**, and `ip_sum` is 0 [OBS]. **Received IP options are delivered in place**: with a
40-byte record-route option the header comes back with `ip_hl` 15 (60 bytes), the options after the 20
fixed bytes, the payload at +60, and `ip_len` still the payload only (excluding the options) [OBS]. IBM delivers ICMP to raw sockets **except the requests it
answers itself** (echo and timestamp measured) [OBS].

### 14.6 Limited broadcast

Sending to 255.255.255.255 needs **SO_BROADCAST** (else EACCES 13, even with SO_L_BROADCAST). With
SO_BROADCAST alone one copy goes out the interface routing chooses for 255.255.255.255, sourced from that
interface's address or the bound address. **With SO_BROADCAST + SO_L_BROADCAST one copy goes out every
UP interface**, each sourced from that interface's own address (0.0.0.0 for an UP interface without
one), ignoring `bind` and routing. `sendto` returns the datagram length either way [OBS].

---

## 15. Measured edges

### 15.1 A UDP send larger than SO_SNDBUF hangs the stack

- **The trap**: expecting BSD's EMSGSIZE for a datagram bigger than the send buffer.
- **The fact** [OBS: reproduced three times, two boots]: `sendto` on an AF_INET SOCK_DGRAM socket with
  a length **one byte over `so_snd.sb_hiwat`** (9217 at the default 9216; 4097 after SO_SNDBUF 4096,
  **even non-blocking**; with SO_SNDTIMEO 2 s too) **never returns**, and within seconds **the whole
  TCP/IP stack stops answering** (no ping, no ssh, the ARP entry goes incomplete) while OS/2 itself keeps
  running. A length equal to SO_SNDBUF works. [OBS-RE] SOCKETSK's `sosend` has BSD's `atomic && resid >
  hiwat -> EMSGSIZE` test, but on the user-data path it compares an uninitialised length; where it then
  spins was not traced.
- **The tell**: a program sending large datagrams takes the machine off the network.

### 15.2 The datagram size edges

With SO_SNDBUF at least the size [OBS]:
- the limit at `sosend` is `sb_hiwat` itself - no separate maximum datagram size; 9217 ... 65508 are
  accepted;
- **65508** is accepted and lost: UDP output stores `ip_len = (short)(len + 28)`, which wraps to 0
  [OBS-RE];
- **every length above 65508 -> EINVAL (22)**: UDP output's first test is a signed compare of the packet
  length with FFE4h [OBS-RE: AFINETK.SYS object 3 at 27D59h]; it is not ip_len wrapping. Sampled 65509-65535
  [OBS];
- **65507 is not a size edge**: on a quiet stack it is accepted to lan0's own address and to the wire path.
  ENOBUFS (55) appears only after earlier lost large datagrams have filled IP reassembly - `netstat -m`'s
  reassembly mbufs rise and the free clusters fall, and both recover within 90 s [OBS]. So a large send
  answering ENOBUFS says the buffer pool is low, not that the size is wrong;
- **loopback delivery stops at 33256 bytes**: 33256 arrives, 33257 is lost (sendto still returns the size),
  on lo and to lan0's own address alike [OBS]; 33256 + the 8-byte UDP header = 33264 = 22 x 1512, 1512
  being lo's MTU of 1536 less the 20-byte IP header, rounded down to the 8-byte fragment unit - so it fits
  a 22-fragment reassembly limit [INF, the reassembly code not read];
- **the errors that come first** [OBS-RE: SOCKETSK.SYS sosend, object 3 at C4D4h-C556h; AFINETK.SYS UDP
  output]: a socket shut down for sending -> EPIPE (32); a pending socket error is returned **and left set**,
  so every later send gets it again; an unconnected socket sending with no address -> EDESTADDRREQ (39), at
  every size [OBS]; then the length test above; then an address on a connected socket -> EISCONN (56); then
  `in_pcbconnect`'s checks; and the datagram still goes through `ip_output`, which can refuse it (EACCES for
  255.255.255.255 with SO_L_BROADCAST but not SO_BROADCAST, before any length handling);
- IBM fragments on the wire (1473 bytes -> 2 fragments, 20000 -> 14).

### 15.3 Default socket buffers

[OBS, matching each protocol's attach in the image]

| socket | SNDBUF / RCVBUF |
|---|---|
| TCP | 32768 / 32768 |
| UDP | 9216 / 41600 |
| raw | 8192 / 8192 |
| PF_ROUTE | 8192 / 8192 |
| AF_OS2 stream | 10240 / 10240 |
| AF_OS2 dgram | 2048 / 4096 |

TCP and UDP defaults are INETCFG-tunable. **An accepted TCP socket does not keep the listener's
sizes**: a listener at 60000/100000 accepted a socket reading 32912/32912, as the connecting client
(32768 rounded up to two loopback MSSs); the step that resets them was not identified [OBS]. `sbreserve`
accepts `cc < 246724` (section 11.1).

### 15.4 AF_OS2 binding

`struct sockaddr_un {u_char len; u_char family; char path[108]}`, 110 bytes [DOC-IBM `tcppr` "Local IPC
Address Format"]. [OBS-RE; OBS]: bind with namelen != 110 -> **36**; already bound -> 36; family != 1 ->
47; an empty path auto-names `\socket\<n>` (a small decimal counter, shared with the implicit bind at
connect); **a path not beginning `\socket\` (case-sensitive), or nothing after it -> 23** (`tcppr` says
"should"; IBM enforces it); a name taken -> 48. connect: a missing name -> 49; no listener -> 61; a type
mismatch -> 41; a full-length name without a NUL -> 40. listen on DGRAM, SENSE, OOB, any
control/rights mbuf -> 45; send on an unconnected stream -> 36; after shutdown -> EPIPE (32).

---

## Sources opened

- Toolkit 4.5 `H/genio.h` (call numbers, `MAXTRACEBYTES`), `H/entry.h` (`struct PDDBuffer`, `struct
  R0Buffer`), `H/SYS/ioctlos2.h` (`struct bndreq`, SIOCSHOSTID, SIOCGIFBOUND, SIOSTAT*),
  `H/SYS/sysctl.h` (`struct inetcfg_ctl`), `H/NETINET/tcp_var.h` (ICFG_* codes, INETCFG names),
  `H/NET/if.h` (`struct ifconf`), `H/NET/if_arp.h` (`struct arpreq_tr`), `H/STACK16/SYS/ioctl.h`,
  `H/STACK16/SYS/select.h`; `SAMPLES/TCPIPTK/R0LIB32` (readme and libraries); `tcppr` (TCP_MSL,
  gethostid, Local IPC Address Format, passing sockets between processes); `mptspref` (socket()).
- Unpublished RE notes on SOCKETSK.SYS, AFINETK.SYS, AFOS2.SYS, CNTRL.EXE, TCPIP32.DLL, INETWAIT.EXE,
  TCPBEUI.OS2 and NETWKSTA.200 (MPTS 6.01), and probe runs on a Warp Server for e-Business clone.
</content>
</invoke>
