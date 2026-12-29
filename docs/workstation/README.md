# Workstation runbook

## What it is

The **Workstation** is the physical desktop machine `workstation01` at
`192.168.0.19`. It runs Fedora 45 KDE and is used without a monitor, over the
wired network, as a remote desktop and game streaming host. It is neither a
**Node** nor a **Standalone VM**: it never joins the cluster, the site playbook
never contacts it, and nothing always-on depends on it.

See [ADR 0014: The Workstation is a physical machine that sleeps](../adr/0014-the-workstation-is-a-physical-machine-that-sleeps.md)
and the **Workstation** entry in [CONTEXT.md](../../CONTEXT.md).

The trusted control machine `dev01` (`192.168.0.100`) manages the Workstation
over SSH and wakes it; the Workstation never manages `dev01`. The Workstation
holds no homelab credentials. Its disk is not encrypted, because it must start
with nobody present, and nothing on it may be the only copy: it has no backups.

As the default from ADR 0014, its display is the KWin virtual output
`Virtual-workstation`, created by the desktop user service
`workstation-display.service` (`krfb-virtualmonitor --name workstation`), and it
suspends after 30 idle minutes
(`workstation_idle_action: suspend`). No monitor or dummy plug is connected.

## Firmware settings

Set these in the firmware before installing:

- Secure Boot: off, so the locally built NVIDIA module loads without enrolling
  a key.
- Wake-on-LAN: on, for the wired connection.
- The setting that cuts standby power (`ErP` or `Deep Sleep`): off, so
  Wake-on-LAN keeps working.
- S3 sleep: allowed, if the firmware offers a choice.

The exact BIOS/UEFI menu names are the ones recorded in #332 when the install is
done; this runbook does not invent vendor-specific names.

These display and idle-action defaults follow ADR 0014 and will be updated if
#335 or #339 chooses otherwise.

## Rebuild from an empty disk

**The install erases the disk chosen by its persistent ID.** Everything on that
disk is lost, including the user state: Moonlight pairings, the Steam login,
games, and KDE preferences. Copy anything worth keeping first. The Workstation
has no backups, and nothing on it may be the only copy.

The vault inputs are in the encrypted
`ansible/group_vars/all/vault.yml` (placeholders are in
`ansible/vault.yml.example`). Never put their values in the repository or in an
issue:

- `vault_workstation_disk_id`: the persistent disk ID of the target disk;
  Kickstart uses only this disk.
- `vault_workstation_mac`: the wired hardware address for Wake-on-LAN.
- `vault_workstation_sunshine_password`: the Sunshine administration password.
- `vault_workstation_timezone`: optional; defaults to `Etc/UTC`.

Changing `ansible/group_vars/all/vault.yml` requires a new recovery bundle as
described in [recovery bundle](../platform/recovery-bundle.md); verify it with
`python3 scripts/recovery_bundle.py verify`.

The install needs a monitor and keyboard at the machine for the install only.
Prepare a USB stick with the Fedora 45 Everything network installer, after
checking its published checksum. The Workstation address is static at
`192.168.0.19`, outside the router's DHCP range.

1. On the trusted control machine, from the repository root:

   ```bash
   cd ansible
   ansible-playbook -i inventory.yml --ask-vault-pass playbooks/workstation-kickstart.yml
   ```

   The playbook refuses to render when `vault_workstation_disk_id` or the SSH
   public key is missing or invalid. It renders the Kickstart file outside the
   repository, begins serving it on `192.168.0.100:8080`, and prints the
   `inst.ks=http://192.168.0.100:8080/workstation01.ks` line. Keep the playbook
   running until the install has restarted.

2. Start the Workstation from the USB stick and add the printed `inst.ks=`
   option to the boot entry. The installer should ask no question between the
   boot option and the restart. It installs Fedora 45 on the chosen disk with a
   static address for `workstation01`, SSH access for `justin` from
   `workstation_ssh_public_key_path`, and no passwords in the Kickstart file.

3. After the restart, confirm the SSH host key at the machine's own console:
   compare the fingerprint of `/etc/ssh/ssh_host_ed25519_key.pub` there with
   the fingerprint `ssh-keyscan -t ed25519 192.168.0.19 | ssh-keygen -lf -`
   reports from the trusted control machine. Then press Enter to stop the
   serving playbook. It stops the HTTP server and removes the rendered file.
   Remove the USB stick.

4. From `ansible/` on the trusted control machine, configure the Workstation
   twice. `playbooks/workstation.yml` wakes it first, then installs and
   configures everything else: Wake-on-LAN, the firewall, idle sleep, RPM
   Fusion and the NVIDIA driver, the KDE desktop and virtual display, Sunshine,
   and Steam.

   ```bash
   ansible-playbook -i inventory.yml --ask-vault-pass playbooks/workstation.yml
   ansible-playbook -i inventory.yml --ask-vault-pass playbooks/workstation.yml
   ```

   The second run must end with `changed=0 failed=0`.

5. Run the read-only check:

   ```bash
   ansible-playbook -i inventory.yml --ask-vault-pass playbooks/workstation-check.yml
   ```

   Every gate must print `PASS` and the playbook must end with `failed=0`.

6. Disconnect the monitor. If `vault.yml` changed, create and verify a new
   recovery bundle as required by
   [recovery bundle](../platform/recovery-bundle.md).

`playbooks/workstation-check.yml` never wakes or changes the machine.

## Pair a client

Sunshine's administration page listens on TCP 47990, which stays closed to the
LAN. Reach it through an SSH tunnel from a machine on the LAN that can SSH to
the Workstation:

```bash
ssh -N -L 47990:192.168.0.19:47990 justin@192.168.0.19
```

Leave the tunnel open and browse to `https://localhost:47990`. Sign in with the
Sunshine user `sunshine` and `vault_workstation_sunshine_password` from the
vault. Close the tunnel when pairing is finished; never open port 47990 in the
firewall.

In Moonlight on the LAN, add the machine by its address `192.168.0.19`.
Automatic discovery is not opened, so the machine is added by address rather
than found. Choose it, note the pairing PIN Moonlight displays, and enter that
PIN on the Sunshine administration page. Repeat for each client. The apps
offered are `Desktop` and `Steam Big Picture`.

Pairings are user state and are lost on rebuild.

## Wake and sleep

From the trusted control machine, from the repository root:

```bash
cd ansible
ansible-playbook -i inventory.yml --ask-vault-pass playbooks/workstation-wake.yml
```

The wake playbook sends a Wake-on-LAN magic packet with `vault_workstation_mac`
(never printed) to broadcast `192.168.0.255` port 9, then waits for SSH on
`192.168.0.19:22`. `playbooks/workstation.yml` and
`playbooks/workstation-update.yml` run it first. Waking needs the firmware
settings above and a passing `wake-armed` gate.

Moonlight on the LAN can also send Wake-on-LAN to start the Workstation. If it
asks for the hardware address, read `vault_workstation_mac` from the vault and
enter it on the client; never put it in the repository or in an issue.

`workstation-idle-sleep.timer` runs every minute. After 30 idle minutes
(`workstation_idle_minutes: 30`), the machine runs `systemctl suspend`
(`workstation_idle_action: suspend`; the default from ADR 0014, to be updated if
#335 chooses otherwise). The count starts again after a boot or resume and
whenever the machine is busy. It is busy when:

- an SSH session is open (a `loginctl` session with `Service=sshd` and state
  other than `closing`);
- a stream is running (any NVIDIA encoder session count above 0);
- a program holds a blocking sleep inhibitor (mode `block`, with `sleep` in
  what it inhibits).

If any of those cannot be read or understood, the machine stays awake.

To keep a long job awake, wrap it in a systemd sleep inhibitor on the
Workstation:

```bash
systemd-inhibit --what=sleep --why="long job" your-command
```

An open SSH session also keeps it awake. A detached background process with no
SSH session does not; use `systemd-inhibit` for a job that outlives the shell.
`systemd-inhibit --list` shows the current inhibitors.

## Update

Updates happen only through the update playbook; no automatic updates are
configured. From `ansible/` on the trusted control machine:

```bash
ansible-playbook -i inventory.yml --ask-vault-pass playbooks/workstation-update.yml
```

It wakes the Workstation, ensures `/etc/dnf/dnf.conf` keeps at least three
kernels (`installonly_limit` of at least 3), updates all packages, installs
`kernel-devel` for the kernel that starts next (`grubby --default-kernel`),
builds the NVIDIA module with `akmods --force --kernels <kernel>` when needed,
and requires `modinfo -k <kernel> nvidia` before restarting. It restarts only
when the running kernel or loaded driver changed, waits for SSH, and ends with
`playbooks/workstation-check.yml`.

If the NVIDIA module was not built, the playbook stops before any restart and
reports `The NVIDIA module was not built for kernel <version>`. Do not restart
the machine. SSH still works. Over SSH:

1. Check the kernel that starts next and the installed packages:
   `grubby --default-kernel`, `rpm -q kernel-devel-<version> akmod-nvidia`, and
   `journalctl -b | grep -i akmod`.
2. Install `kernel-devel-<version>` if it is missing, then build the module:

   ```bash
   sudo dnf install kernel-devel-<version>
   sudo akmods --force --kernels <version>
   modinfo -k <version> nvidia
   ```

3. When `modinfo` succeeds, re-run `playbooks/workstation-update.yml`. If the
   build still fails, boot an older kernel (next section) or rebuild from an
   empty disk.

## Go back to an older kernel

Kernels are kept by the `installonly_limit` setting the update playbook
enforces. SSH still works when the desktop does not start, so this needs no
monitor.

```bash
ssh justin@192.168.0.19
grubby --default-kernel
grubby --info=ALL
```

Choose an older kernel from the list. Confirm its NVIDIA module exists, or
build it first:

```bash
modinfo -k <older-kernel> nvidia
sudo dnf install kernel-devel-<older-kernel>
sudo akmods --force --kernels <older-kernel>
modinfo -k <older-kernel> nvidia
```

Make it the default and restart:

```bash
sudo grubby --set-default /boot/vmlinuz-<older-kernel>
sudo reboot
```

After SSH answers again, run `playbooks/workstation-check.yml` from the trusted
control machine. To return to the newer kernel, use the path saved from
`grubby --info=ALL` for that kernel; make sure its module exists first:

```bash
sudo grubby --set-default /boot/vmlinuz-<newer-kernel>
sudo reboot
```

Run `playbooks/workstation-check.yml` again.

## When the desktop does not start

SSH works even when the desktop does not start. From the trusted control
machine, from `ansible/`:

```bash
ansible-playbook -i inventory.yml --ask-vault-pass playbooks/workstation-check.yml
```

The check is read-only and never wakes the machine. Each gate prints
`<gate>: PASS` or `<gate>: FAIL (<reason>)`, all gates run, and the play fails
if any gate failed. If `ssh` fails, gates that need SSH print `FAIL (no SSH)`;
the local port probes still run.

- `ssh`: the trusted control machine can log in as `justin` on
  `192.168.0.19:22`. Failure `cannot log in`: the machine may be asleep or off
  (wake it with `playbooks/workstation-wake.yml`), disconnected, or `sshd` or
  firewalld is not running. Look at `systemctl status sshd` and
  `sudo firewall-cmd --list-all` over SSH or at the console.
- `ports`: default zone rich rules equal the allowed LAN rules from
  `192.168.0.0/24` (TCP 22, 47984, 47989, 48010 and UDP 47998-48000), with no
  general services or ports; every allowed TCP port answers and forbidden TCP
  ports 111, 631, 3389, 5900 and 47990 do not. Look at
  `sudo firewall-cmd --list-all`, `sudo firewall-cmd --permanent --list-all`,
  and `sudo firewall-cmd --list-rich-rules`, then re-run
  `playbooks/workstation.yml`. Port 47990 must stay closed; use the SSH tunnel.
- `wake-armed`: the active wired device reports `Wake-on: g` in `ethtool`.
  Failure reasons name network read failure, no active wired device, `ethtool`
  failure, or `Wake-on not armed`. Look at
  `nmcli -t -f DEVICE,TYPE,STATE device status`, `sudo ethtool <device>`, and
  the firmware settings, then re-run `playbooks/workstation.yml`.
- `nvidia`: the `nvidia` module is loaded, `modinfo -k $(uname -r) nvidia`
  succeeds, `nvidia-smi` names `RTX 3080`, and `nvidia-suspend.service` and
  `nvidia-resume.service` are enabled. Look at `lsmod | grep '^nvidia '`,
  `modinfo -k $(uname -r) nvidia`, `nvidia-smi`,
  `systemctl status nvidia-suspend.service nvidia-resume.service`, and
  `journalctl -b -k | grep -i nvidia`. Build the module for the running kernel
  with `sudo akmods --force --kernels $(uname -r)`, re-run
  `playbooks/workstation.yml`, or boot an older kernel.
- `desktop-session`: `desktop` has an active Wayland session on seat 0, and
  `kwin_wayland` runs as `desktop`. Look at `loginctl list-sessions`,
  `loginctl show-session <id> -p Name -p Type -p Seat -p State`,
  `pgrep -u desktop -x kwin_wayland`, `systemctl status plasmalogin.service`,
  `/etc/plasmalogin.conf.d/workstation-autologin.conf`, and
  `journalctl -b -u plasmalogin.service`, then re-run
  `playbooks/workstation.yml`.
- `display`: the desktop user service `workstation-display.service` is active,
  and `kscreen-doctor -o` shows `Virtual-workstation` as the only enabled
  output. Look at the user service status as `desktop`
  (`sudo -u desktop env XDG_RUNTIME_DIR=/run/user/$(id -u desktop) DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u desktop)/bus systemctl --user status workstation-display.service`),
  `kscreen-doctor -o`, `/home/desktop/.config/systemd/user/workstation-display.service`,
  and `/usr/local/bin/workstation-display-configure`, then re-run
  `playbooks/workstation.yml`. `krfb-virtualmonitor` creates the output.
- `sunshine`: the desktop user service `app-dev.lizardbyte.app.Sunshine.service`
  is active, `sunshine --version` reports the pinned Sunshine version, and
  `/home/desktop/.config/sunshine/apps.json` names exactly `Desktop` and
  `Steam Big Picture`. Look at the user service status as `desktop`, its
  journal, `/home/desktop/.config/sunshine/sunshine.conf`, `apps.json`, and
  `/home/desktop/.config/systemd/user/app-dev.lizardbyte.app.Sunshine.service.d/workstation.conf`,
  then re-run `playbooks/workstation.yml`. Reach the administration page
  through the SSH tunnel.
- `idle-sleep`: `workstation-idle-sleep.timer` is active, and the last
  `workstation-idle-sleep.service` run has `Result=success`,
  `ExecMainStatus=0`, and ran less than two minutes ago. Look at
  `systemctl status workstation-idle-sleep.timer workstation-idle-sleep.service`,
  `journalctl -u workstation-idle-sleep.service`,
  `/etc/workstation/idle-sleep.conf`, and
  `/run/workstation-idle-sleep/state.json`, then re-run
  `playbooks/workstation.yml`.

## Restore user state by hand

Kickstart does only what Ansible needs to connect; Ansible owns the rest. User
state is not in the repository and is not backed up, so after a rebuild restore
it by hand once the playbook and check pass:

- **Moonlight pairings**: pair each client again through the SSH tunnel, as in
  Pair a client. Ansible does not restore pairings.
- **Steam login**: start Steam as `desktop`, through the Desktop or Steam Big
  Picture stream or the desktop session, and sign in. Complete Steam Guard at
  the client.
- **Games**: install or download the game libraries again. Anything not saved
  elsewhere, such as in Steam Cloud, is lost with the disk.
- **KDE preferences**: redo preferences changed in System Settings as
  `desktop`. Ansible reapplies only the keys it owns on each run (no lock
  screen, no screen power-off or KDE suspend, KWallet off, and autologin);
  other manual changes are not templated.
