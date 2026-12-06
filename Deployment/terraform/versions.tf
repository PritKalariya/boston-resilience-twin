terraform {
  required_version = ">= 1.5"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.0"
    }
    # time_sleep only: the wait for the project 2 metrics scope link (monitoring.tf, #171).
    time = {
      source  = "hashicorp/time"
      version = "~> 0.13"
    }
  }

  # The state bucket already exists and is not managed by this config.
  # It is removed by hand at teardown; see docs/runbook/project-1-terraform.md.
  backend "gcs" {
    bucket = "boston-resilience-twin-tfstate"
    prefix = "project1"
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
  zone    = var.zone
}
