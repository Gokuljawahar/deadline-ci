# Setting up a QNX 8.0 target on Ubuntu (QEMU)

These are the exact steps used to develop deadline-ci on an Ubuntu laptop.

## 1. QNX SDP 8.0
1. Create a myQNX account and request the free **QNX Everywhere** non-commercial license.
2. In the myQNX License Manager, **Accept** the license and **Deploy** it to your own email.
3. Download **QNX Software Center (Linux hosts)**, then run `chmod +x qnx-setup-*.run && ./qnx-setup-*.run`.
4. In Software Center: **Add Installation → QNX Software Development Platform 8.0** (default folder `~/qnx800`).
5. Check it works:
   ```bash
   source ~/qnx800/qnxsdp-env.sh
   qcc -V          # lists gcc_ntox86_64, gcc_ntoaarch64le, ...
   ```

## 2. QEMU target
```bash
sudo apt install -y qemu-system-x86 qemu-utils cpu-checker bridge-utils
kvm-ok                                    # "KVM acceleration can be used"
ls ~/.ssh/id_ed25519.pub || ssh-keygen -t ed25519

mkdir -p ~/qnxvm && cd ~/qnxvm
source ~/qnx800/qnxsdp-env.sh
mkqnximage --type=qemu --arch=x86_64 --ssh-ident=$HOME/.ssh/id_ed25519.pub --build --run
```
That terminal becomes the QNX console (`#` prompt). Quit QEMU with **Ctrl-A then X**.

## 3. Host networking
The VM falls back to a link-local address (for example `169.254.33.17`; check with `ifconfig` in QNX). In a **second** terminal:
```bash
scripts/qnx-net.sh 169.254.33.17      # brings br0 up, adds 169.254.33.1/16, tests SSH
```
Run it again after every reboot.

## 4. Run deadline-ci
```bash
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/deadline-ci run -c examples/brake-controller/deadline.yaml --update-baseline
git add examples/brake-controller/.deadline-ci/*.baseline.json && git commit -m "Add QNX timing baseline"
```

## 5. Self-hosted GitHub runner (optional, for PR checks)
1. In the repo: **Settings → Actions → Runners → New self-hosted runner → Linux**, and follow the commands shown.
2. When asked for labels, add `qnx`.
3. Keep the QNX VM running and `scripts/qnx-net.sh` applied, then start the runner with `./run.sh`.
4. Optionally set the `QNX_TARGET_HOST` and `QNX_SDP` environment variables in the runner's `.env` file.

The workflow never runs for pull requests from forks, because they would execute untrusted code on your machine.
