---
title: Import clients from a CSV file
slug: import-clients-from-csv
url: https://help.larkbill.example/articles/import-clients-from-csv
category: Data and integrations
updated: 2026-07-24
---

# Import clients from a CSV file

Bring your client list into Larkbill in one go instead of typing each client.

## Prepare the file

Save your list as a CSV file with one client per row. The file needs a name column and an email column. Address, phone, tax ID and currency columns are optional. Download our template from the import page to see the layout.

## Import

Go to Clients > Import, upload the file and match your columns to Larkbill fields. A file can hold up to 5,000 rows.

## Duplicates

A row with the same email address as an existing client is skipped, so importing twice does not create duplicates.

## Errors

Rows with a missing name or an invalid email are not imported. When the import finishes, you can download a list of the rows that failed and the reason for each.
