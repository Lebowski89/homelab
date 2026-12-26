output "canonical_url" {
  value = local.canonical
}

output "cloudflare_nameservers" {
  value = data.cloudflare_zone.site.name_servers
}

output "cloudflare_zone_status" {
  value = data.cloudflare_zone.site.status
}

output "worker_custom_domain" {
  value = cloudflare_workers_custom_domain.site.hostname
}

output "worker_custom_domain_certificate_id" {
  value = cloudflare_workers_custom_domain.site.cert_id
}

output "www_redirect_hostname" {
  value = local.www_hostname
}

output "redirect_ruleset_id" {
  value = cloudflare_ruleset.redirects.id
}

output "dnssec_ds_record" {
  value = cloudflare_zone_dnssec.site.ds
}

output "dnssec_ds" {
  value = {
    key_tag       = cloudflare_zone_dnssec.site.key_tag
    algorithm     = cloudflare_zone_dnssec.site.algorithm
    digest_type   = cloudflare_zone_dnssec.site.digest_type
    digest        = cloudflare_zone_dnssec.site.digest
    digest_alg    = cloudflare_zone_dnssec.site.digest_algorithm
    public_key    = cloudflare_zone_dnssec.site.public_key
    ds            = cloudflare_zone_dnssec.site.ds
    dnssec_status = cloudflare_zone_dnssec.site.status
  }
}
