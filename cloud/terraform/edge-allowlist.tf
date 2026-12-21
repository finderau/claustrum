resource "google_compute_security_policy" "claustrum_edge" {
  count = length(var.edge_allowed_source_cidrs) == 0 ? 0 : 1

  name        = "${local.name}-edge-allowlist"
  description = "Preview source network restrictions before IAP."
  type        = "CLOUD_ARMOR_EDGE"

  dynamic "rule" {
    for_each = chunklist(sort(tolist(var.edge_allowed_source_cidrs)), 10)

    content {
      action      = "allow"
      priority    = 100 + rule.key
      description = "Allow trusted source networks."

      match {
        versioned_expr = "SRC_IPS_V1"
        config {
          src_ip_ranges = rule.value
        }
      }
    }
  }

  rule {
    action      = "deny(403)"
    priority    = 2147483646
    description = "Log requests outside the trusted source ranges."
    preview     = true

    match {
      versioned_expr = "SRC_IPS_V1"
      config {
        src_ip_ranges = ["*"]
      }
    }
  }

  rule {
    action      = "allow"
    priority    = 2147483647
    description = "Keep all traffic flowing through IAP during preview."

    match {
      versioned_expr = "SRC_IPS_V1"
      config {
        src_ip_ranges = ["*"]
      }
    }
  }
}
