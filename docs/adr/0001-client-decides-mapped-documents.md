# The client decides which mapped documents a form offers

A form decides on the client which mapped documents, such as a Return or a Delivery Note, it offers. We did not move this decision to the server, because Books reads documents through `GET /api/v2/document`, which does not run Frappe's `onload`, so the list cannot come with the document. The other options were a Frappe Framework PR or one more request for each form. Neither was worth it, because the client conditions only read fields that the server already calculates.
