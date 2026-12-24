# Rocky runtime image pins

This table records the accepted live container image references on Rocky VM9100
captured read-only on 23 December 2026. The monitoring/foundation declarations
updated in this change and the NetBox/Infisical bootstrap defaults preserve
these pins; the promoted Rocky application declarations in PR #800 preserve the
remaining accepted application references. Merged Renovate updates are not
permission to change a running Rocky service, and canonical `main` declarations
not updated here may still differ from the recorded live state until that
promotion is merged. Any difference requires the cutover guide's digest check
before activation. The phase-1 mount guard fixture is intentionally excluded.

| Container | Accepted image reference | Live state |
| --- | --- | --- |
| `alertmanager` | `docker.io/prom/alertmanager:v0.34.2@sha256:39d8bb3966c694a124428a3a88fbcffd40bd069129ecd47c059f8a3f17c55f3b` | running |
| `alloy-mgt` | `docker.io/grafana/alloy:v1.21.3@sha256:8ab871206bd2d8f89277f53abffee5f452a293980788d52f85fa183a87a505a4` | installed |
| `authelia` | `docker.io/authelia/authelia:4.39.28@sha256:bd97cff4fcbf715b5ff1f9ae286afbe6033afce385302520b0368122d43a6f54` | running |
| `authelia-redis` | `docker.io/valkey/valkey:9.2-alpine@sha256:cdcb7b1c7b6f1c9cb9442c71ac6275e78184657448407b2c1fdde7ee8024f4fb` | running |
| `bazarr` | `ghcr.io/hotio/bazarr:release-v1.6.2@sha256:86b76c5c66a839ca6f6dd15ddb16b43f074dc71d41907b720e176bdede4b6562` | running |
| `blackbox-exporter` | `docker.io/prom/blackbox-exporter:v0.28.0@sha256:e753ff9f3fc458d02cca5eddab5a77e1c175eee484a8925ac7d524f04366c2fc` | installed |
| `forgejo` | `codeberg.org/forgejo/forgejo:15.0.11-rootless` | running |
| `gotify` | `docker.io/gotify/server:3.1.1@sha256:44fc5bbd1c0618878e33073d38c2c13126b48f245c3fe12236b1da48eb203b86` | running |
| `grafana` | `docker.io/grafana/grafana:13.3.0-ubuntu@sha256:c89c524ca215ce8909f3a481d830058f52fd94a6c94c94b6db92fe42e2bac7a4` | running |
| `infisical` | `docker.io/infisical/infisical@sha256:0282cbd5b5e91c45245ec2897845ac181de8308d862f4c1e3166e2605f3784c6` | running |
| `infisical-redis` | `docker.io/valkey/valkey@sha256:a35428eba9043cc0b79dbe54100f0c92784f2de00ad09b01182bfb1c5c83d1bd` | running |
| `lidarr` | `ghcr.io/hotio/lidarr:release-3.1.6.5079@sha256:6f70e4ca6b5c273e5d8884aae2288ff47bb2e20df67ab22db59f237f03aee3bf` | running |
| `loki` | `docker.io/grafana/loki:3.7.9@sha256:0db216b630ae1f348a1584c67f3cead8b4c1fc839169a39501db664744158e28` | running |
| `netbox` | `lscr.io/linuxserver/netbox:v4.7.5-ls391` | running |
| `netbox-postgres` | `docker.io/library/postgres:18.6` | running |
| `netbox-redis` | `docker.io/valkey/valkey:9.2-alpine` | running |
| `nzbhydra2` | `ghcr.io/hotio/nzbhydra2:release-v8.9.0@sha256:5880aa8848fa0c3e096fda9a476989018f9c12df6ac4e4ae90d0ff0c461b2be1` | running |
| `opencloud` | `docker.io/opencloudeu/opencloud-rolling:7.5.0@sha256:6db1cfb06d430a663f16e9f33dcd4596d82a4875be0b4df233c26ce5f667ea74` | running |
| `prometheus` | `docker.io/prom/prometheus:v3.15.1@sha256:fa3302279710be2f21a8301ec17a8b4f2301fd829bd113839b3b6b02b6f191a2` | running |
| `prowlarr` | `ghcr.io/hotio/prowlarr:release-2.6.5.5623@sha256:e8728c6c4c8d11cade29349113f5041bb78cb3ef474d491d78e6b60156af24fe` | running |
| `qbittorrent` | `ghcr.io/hotio/qbittorrent:release-v5.2.4@sha256:2d8325e9905ca7f642b814037193b2f67ac7b609f5b9fb2972057d5527913f33` | installed |
| `qui` | `ghcr.io/autobrr/qui:v1.33.1@sha256:c83ce0370ab372c931ccb3f0ddd0eb1bc850026ce9eafc13ce94443f6f2a2cd3` | running |
| `radarr` | `ghcr.io/hotio/radarr:nightly-7.0.1.10833@sha256:bf79adaeac8b7d1d8f67e46a1ecd804eb3b28ef3a6ba7c7510152a87c3028e1f` | running |
| `radarr-4k` | `ghcr.io/hotio/radarr:nightly-7.0.1.10833@sha256:bf79adaeac8b7d1d8f67e46a1ecd804eb3b28ef3a6ba7c7510152a87c3028e1f` | running |
| `recyclarr` | `ghcr.io/recyclarr/recyclarr:8.8.0@sha256:b1fbb929ba718fdbdac2c1fc25b32b0ae916d7a5a0892c2068c9bfae6f1a9209` | running |
| `romm` | `ghcr.io/rommapp/romm:5.3.1@sha256:0d66b4ea152a237c7f24b95e87459f46d3c596a7c0b35a82f26bc971487278b3` | running |
| `sabnzbd` | `ghcr.io/hotio/sabnzbd:release-v5.1.3@sha256:470101a02fdbf5cee23fc83d535fb1e0a98c0def43ae246d26615a10834d70d4` | running |
| `scraparr` | `docker.io/thegameprofi/scraparr:3.2.0@sha256:b9f79a85c33564dfdb1e50ab3d725faeb27b89f4ad5cae7013e39e2f572a8085` | running |
| `seerr` | `ghcr.io/hotio/seerr:release-v3.5.1@sha256:b98c3d463a65e9da88fe2b898bd343d74174358c1f09b19a24ea0c2dd455b218` | running |
| `sonarr` | `ghcr.io/hotio/sonarr:nightly-5.0.0.2838@sha256:dfeb7d62bec1b5e5f55143bf2c102c31c92c4e285a5cffabbfb97e8556367336` | running |
| `sonarr-4k` | `ghcr.io/hotio/sonarr:nightly-5.0.0.2838@sha256:dfeb7d62bec1b5e5f55143bf2c102c31c92c4e285a5cffabbfb97e8556367336` | running |
| `sportarr` | `docker.io/sportarr/sportarr:4.1.11.1121@sha256:5747ba701adac29fdf3c5139e4a9437c4b9d4f61ce8cddfe7a8b8194bd8fc46a` | installed |
| `stash` | `ghcr.io/hotio/stash:release-v0.31.1@sha256:ea8cc23cdd9384c9de8015607343a0cf16c21aa502a57c4310f6b2754c041c5f` | running |
| `traefik` | `docker.io/library/traefik:v3.7.17@sha256:f4bb143d1135a579b630ed491e17ec50f6f7c9c6a30585ff3d385471d2a86f5a` | running |
| `unpackerr` | `ghcr.io/unpackerr/unpackerr:v1.0.0@sha256:21c6bfa4f4c86ab2dd0232da0dfb3ed4c5d929e42e09894e7b4d2154d0c144f6` | installed |
| `upbrr` | `ghcr.io/autobrr/upbrr:0.4.1@sha256:b8c8f3744884ab7683e23b7cf57b31ae0d017555bb6d53b109a6546e9aa02ccf` | running |
| `vaultwarden` | `docker.io/vaultwarden/server:1.37.5@sha256:4fe17f415f90087377d37c755e0ea3cf189dcc6794e49cdd2a9adbb4937d9e1f` | running |
| `whisparr` | `ghcr.io/hotio/whisparr:v3-3.6.5-release.1886@sha256:c21ee73285865bb89ccea37aa01bc403744bb2697898689aed03f24e85ff58cf` | running |

Infisical and Infisical Redis keep the digest-pinned references recorded in
`ansible/roles/infisical/defaults/main.yml`; their live units reference the same
digests. NetBox, NetBox PostgreSQL and NetBox Redis retain the accepted live tag
pins in `ansible/roles/netbox/defaults/main.yml`.

Stash is a known mismatch on this branch: the accepted live reference is
`ghcr.io/hotio/stash:release-v0.31.1@sha256:ea8cc23cdd9384c9de8015607343a0cf16c21aa502a57c4310f6b2754c041c5f`,
while both the canonical declaration and the Rocky cutover candidate still
declare `ghcr.io/hotio/stash:release-v0.32.1`. PR #800 promotes the accepted
Rocky declaration with the live digest; until it merges, preserve the live
Stash image and perform the cutover guide's required digest check before
activation. Do not treat the current branch declarations as preserving the
live Stash pin.

The legacy `alloy.targets.workers` placement retains the previously declared
`docker.io/grafana/alloy:v1.23.0` image so a worker deployment does not select
the older accepted Rocky `alloy-mgt` pin by inheritance. Only the Rocky
`alloy-mgt`/native collector pins use `v1.21.3` as recorded above.
