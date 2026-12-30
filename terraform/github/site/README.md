<!-- BEGIN_TF_DOCS -->


## Resources

| Name | Type |
|------|------|

## Inputs

| Name | Description | Type | Default | Required |
|------|-------------|------|---------|:--------:|
| <a name="input_default_branch"></a> [default\_branch](#input\_default\_branch) | Default branch targeted by the optional branch ruleset. | `string` | `"main"` | no |
| <a name="input_enable_branch_protection"></a> [enable\_branch\_protection](#input\_enable\_branch\_protection) | Manage the default-branch ruleset. Private repository rulesets require a GitHub plan that supports them; keep false when the current plan does not, to avoid paid features or failed applies. | `bool` | `false` | no |
| <a name="input_github_owner"></a> [github\_owner](#input\_github\_owner) | GitHub owner/user/org for the website repository. | `string` | n/a | yes |
| <a name="input_github_token"></a> [github\_token](#input\_github\_token) | Fine-grained GitHub token scoped to the website repository. | `string` | n/a | yes |
| <a name="input_has_discussions"></a> [has\_discussions](#input\_has\_discussions) | Enable repository discussions. | `bool` | `false` | no |
| <a name="input_has_issues"></a> [has\_issues](#input\_has\_issues) | Enable repository issues. | `bool` | `true` | no |
| <a name="input_has_projects"></a> [has\_projects](#input\_has\_projects) | Enable repository projects. | `bool` | `false` | no |
| <a name="input_has_wiki"></a> [has\_wiki](#input\_has\_wiki) | Enable repository wiki. | `bool` | `false` | no |
| <a name="input_repository_description"></a> [repository\_description](#input\_repository\_description) | Repository description. Match the existing GitHub description before applying to avoid unnecessary changes. | `string` | n/a | yes |
| <a name="input_repository_name"></a> [repository\_name](#input\_repository\_name) | Existing website repository to manage. | `string` | n/a | yes |
| <a name="input_repository_visibility"></a> [repository\_visibility](#input\_repository\_visibility) | Repository visibility. | `string` | `"private"` | no |

## Outputs

| Name | Description |
|------|-------------|
| <a name="output_main_ruleset_id"></a> [main\_ruleset\_id](#output\_main\_ruleset\_id) | n/a |
| <a name="output_repository_full_name"></a> [repository\_full\_name](#output\_repository\_full\_name) | n/a |
| <a name="output_repository_http_clone_url"></a> [repository\_http\_clone\_url](#output\_repository\_http\_clone\_url) | n/a |
| <a name="output_repository_name"></a> [repository\_name](#output\_repository\_name) | n/a |
| <a name="output_repository_ssh_clone_url"></a> [repository\_ssh\_clone\_url](#output\_repository\_ssh\_clone\_url) | n/a |
<!-- END_TF_DOCS -->