# Uploads and private originals

Sign in, open **Documents** and choose **Upload invoice**. Upload one `.pdf` file, up to 20 MiB by
default. Intake checks the PDF header and actual received byte count, hashes the
original bytes with SHA-256 and preserves them without preprocessing. A repeated
upload opens the existing document, even if its filename or source house folder
differs. Filenames never assign a property.

**Delete document** is available for every document, including approved invoices;
see [delete a document and start again](review.md#delete-a-document-and-start-again).

**Documents** defaults to **Needs attention**, showing unfinished reviews and storage
problems. Select **All** or **Done** to include completed PDFs and manual entries.
The status filter applies when changed. **Upload invoice** opens the file picker and
uploads the selected PDF; upload errors remain visible on Documents. Without JavaScript,
the page shows a file field and an upload button.
The document page provides
status messages, identity conflicts when recognized, review/re-parsing actions and
**Retry storage** for interrupted storage operations. Under **Original PDF**, **View** and
**Download** require an active signed-in session and check the stored
checksum. Viewing uses inline disposition; downloading uses attachment disposition.
Both use private/no-store headers. No static or media URL serves the originals.
An approved PDF left in the inbox stays in **Needs attention**, with **Retry storage**
available until its original is published.

The document page keeps the actions together: **Review invoice** is the primary action,
re-parsing and storage recovery follow it, and **Delete document** is last. The page
does not repeat the review values. An unreviewed extraction is summarized as **Extracted
proposal** with its vendor, reference, date, total and review-issue count; choose
**Review invoice** for the fields, allocations and billed usage. The approved invoice
appears with saved invoice fields, property/service costs and signed usage once reviewed.
Earlier extracted values remain in collapsed **Extraction history**; their warnings do not
require another approval. For approved invoices, review starts from the saved values. A
newer extraction that differs or carries warnings offers **Load latest extraction** inside
review.
See [review and correction](review.md).

Invoices without an obtainable original start under **Invoices → Add manual invoice**
instead of intake; see [manual invoices](review.md#manual-invoices-without-an-original).
They have no source file or storage state, so source view/download, re-parsing, storage
retry and recovery do not apply. Approval and reporting are unchanged.

After storing the original, intake runs versioned deterministic parsing and retains
private review proposals. Recognized identities can create review records; intake
creates no approved costs or usage. Unknown, damaged, textless or password-protected
PDFs retain their original bytes and a visible review reason. They can be entered
manually through the review form. Explicit approval validates the complete proposal
and publishes its original. See [parsing and selected re-parsing](parsing.md).

Upload byte limits, original storage paths and the filename layout are deployment
settings; see [upload limits and storage paths](deployment.md#upload-limits-and-storage-paths).
Storage recovery coordination, the shared originals lock and `recover_documents` are
covered in [recovery and backup coordination](backup-and-recovery.md#recovery-and-backup-coordination).
