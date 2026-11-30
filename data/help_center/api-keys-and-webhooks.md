---
title: API keys and webhooks
slug: api-keys-and-webhooks
url: https://help.larkbill.example/articles/api-keys-and-webhooks
category: Data and integrations
updated: 2026-10-08
---

# API keys and webhooks

The Larkbill API lets your own software create invoices and read payments. API access is part of the Business plan.

## Create an API key

Go to Settings > Developers > API keys and choose New key. The key is shown once, so copy it to a safe place. If you lose it, create a new key and delete the old one.

## Rate limit

Each account can make 120 API requests per minute. Requests above the limit get an error and can be retried after a minute.

## Webhooks

Add a webhook address in Settings > Developers > Webhooks to be told when an invoice is paid, viewed or overdue. If your server does not answer, we retry up to 5 times over 24 hours.

## Keep keys secret

An API key gives full access to your account data. Do not share keys in email or chat. Our support team will never ask for one.
