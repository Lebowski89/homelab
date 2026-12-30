locals {
  domain_name  = trimspace(var.domain_name)
  worker_name  = trimspace(var.worker_name)
  www_hostname = "www.${local.domain_name}"
  canonical    = "https://${local.domain_name}"
}

data "cloudflare_zone" "site" {
  zone_id = var.cloudflare_zone_id

  lifecycle {
    postcondition {
      condition     = self.name == local.domain_name
      error_message = "cloudflare_zone_id must identify the ${local.domain_name} zone."
    }
  }
}

# Cloudflare creates the protected apex DNS record and edge certificate when
# this custom domain is attached. Do not create an apex A/AAAA/CNAME record.
resource "cloudflare_workers_custom_domain" "site" {
  account_id = var.cloudflare_account_id
  hostname   = local.domain_name
  service    = local.worker_name
  zone_id    = var.cloudflare_zone_id

  lifecycle {
    prevent_destroy = true
  }
}

# Originless proxied placeholder so Cloudflare can apply the redirect rules to
# the www hostname. Requests never reach this reserved address.
resource "cloudflare_dns_record" "www_redirect" {
  zone_id = var.cloudflare_zone_id
  name    = "www"
  type    = "AAAA"
  content = "100::"
  ttl     = 1
  proxied = true
  comment = "Proxied placeholder for the www to apex redirect; managed by OpenTofu."
}

resource "cloudflare_ruleset" "redirects" {
  zone_id = var.cloudflare_zone_id
  name    = "site redirects"
  kind    = "zone"
  phase   = "http_request_dynamic_redirect"

  rules = [
    {
      ref         = "redirect_www_to_apex"
      description = "Redirect www to the canonical apex over HTTPS"
      expression  = "(http.host eq \"${local.www_hostname}\")"
      action      = "redirect"
      enabled     = true

      action_parameters = {
        from_value = {
          status_code = 301
          target_url = {
            expression = "concat(\"${local.canonical}\", http.request.uri.path)"
          }
          preserve_query_string = true
        }
      }
    },
    {
      ref         = "redirect_http_to_https"
      description = "Redirect HTTP requests for the canonical apex to HTTPS"
      expression  = "(http.host eq \"${local.domain_name}\" and not ssl)"
      action      = "redirect"
      enabled     = true

      action_parameters = {
        from_value = {
          status_code = 301
          target_url = {
            expression = "concat(\"${local.canonical}\", http.request.uri.path)"
          }
          preserve_query_string = true
        }
      }
    },
  ]
}

# Add the resulting DS record at the registrar after this is applied. Remove
# the DS record at the registrar before disabling DNSSEC.
resource "cloudflare_zone_dnssec" "site" {
  zone_id = var.cloudflare_zone_id
  status  = "active"

  lifecycle {
    prevent_destroy = true
  }
}
