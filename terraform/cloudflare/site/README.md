<!-- BEGIN_TF_DOCS -->


## Resources

| Name | Type |
|------|------|
| [cloudflare_zone.site](https://registry.terraform.io/providers/cloudflare/cloudflare/5.28.1/docs/data-sources/zone) | data source |

## Inputs

| Name | Description | Type | Default | Required |
|------|-------------|------|---------|:--------:|
| <a name="input_cloudflare_account_id"></a> [cloudflare\_account\_id](#input\_cloudflare\_account\_id) | Cloudflare account ID that owns the website zone and Worker. | `string` | n/a | yes |
| <a name="input_cloudflare_api_token"></a> [cloudflare\_api\_token](#input\_cloudflare\_api\_token) | Cloudflare API token scoped to the website zone and account. | `string` | n/a | yes |
| <a name="input_cloudflare_zone_id"></a> [cloudflare\_zone\_id](#input\_cloudflare\_zone\_id) | Existing Cloudflare zone ID for the website domain. | `string` | n/a | yes |
| <a name="input_domain_name"></a> [domain\_name](#input\_domain\_name) | Canonical apex domain served by the Cloudflare Worker. | `string` | n/a | yes |
| <a name="input_worker_name"></a> [worker\_name](#input\_worker\_name) | Name of the Cloudflare Worker deployed by Wrangler from the separate website repository. | `string` | n/a | yes |

## Outputs

| Name | Description |
|------|-------------|
| <a name="output_canonical_url"></a> [canonical\_url](#output\_canonical\_url) | n/a |
| <a name="output_cloudflare_nameservers"></a> [cloudflare\_nameservers](#output\_cloudflare\_nameservers) | n/a |
| <a name="output_cloudflare_zone_status"></a> [cloudflare\_zone\_status](#output\_cloudflare\_zone\_status) | n/a |
| <a name="output_dnssec_ds"></a> [dnssec\_ds](#output\_dnssec\_ds) | n/a |
| <a name="output_dnssec_ds_record"></a> [dnssec\_ds\_record](#output\_dnssec\_ds\_record) | n/a |
| <a name="output_redirect_ruleset_id"></a> [redirect\_ruleset\_id](#output\_redirect\_ruleset\_id) | n/a |
| <a name="output_worker_custom_domain"></a> [worker\_custom\_domain](#output\_worker\_custom\_domain) | n/a |
| <a name="output_worker_custom_domain_certificate_id"></a> [worker\_custom\_domain\_certificate\_id](#output\_worker\_custom\_domain\_certificate\_id) | n/a |
| <a name="output_www_redirect_hostname"></a> [www\_redirect\_hostname](#output\_www\_redirect\_hostname) | n/a |
<!-- END_TF_DOCS -->