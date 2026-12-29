# -*- coding: utf-8 -*-
import base64
import logging
import re
import uuid

from odoo import api, fields, models, _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

# item 2: main folders (exactly as you named them)
S3_FOLDERS = {
    "rent.agreement": "rent",
    "rent.license": "licence",
    "rent.owner": "owners",
}


class RentS3Attachment(models.Model):
    _name = "rent.s3.attachment"
    _description = "S3 Document (PDF) for Agreements / Licences / Owners"
    _order = "create_date desc"

    name = fields.Char(required=True)
    res_model = fields.Selection(
        [("rent.agreement", "Rent Agreement"), ("rent.license", "Licence"),
         ("rent.owner", "Owner")], required=True, string="Belongs To")
    res_id = fields.Integer(required=True, string="Record ID")
    record_ref = fields.Reference(
        selection=[
            ("rent.agreement", "Rent Agreement"),
            ("rent.license", "Licence"),
            ("rent.owner", "Owner"),
        ],
        string="Record ID (link)", compute="_compute_record_ref",
    )
    file_name = fields.Char()
    s3_key = fields.Char(readonly=True, copy=False)
    file = fields.Binary(
        string="PDF File", attachment=False,
        help="Stored in S3 only — never inside Odoo. Pick a file on an existing "
             "document and save to replace it.")
    active = fields.Boolean(default=True)

    # ---- S3 helpers (creds from Odoo System Parameters) -----------------
    def _s3_client(self):
        ICP = self.env["ir.config_parameter"].sudo()
        try:
            import boto3
        except ImportError:
            raise UserError(_("Python package 'boto3' is not installed. Run: pip install boto3"))
        key = ICP.get_param("aws_access_key_id")
        secret = ICP.get_param("aws_secret_access_key")
        region = ICP.get_param("aws_s3_region_name")
        if not (key and secret and region):
            raise UserError(_(
                "AWS System Parameters missing. Set aws_access_key_id, "
                "aws_secret_access_key and aws_s3_region_name in System Parameters."))
        return boto3.client("s3", aws_access_key_id=key,
                            aws_secret_access_key=secret, region_name=region)

    def _s3_bucket(self):
        bucket = self.env["ir.config_parameter"].sudo().get_param("aws_s3_bucket_name")
        if not bucket:
            raise UserError(_("Set aws_s3_bucket_name in System Parameters."))
        return bucket

    # item 2: main folder / per-record subfolder -------------------------
    def _s3_prefix(self):
        """rent/<rent no>_<location>/ | licence/<licence no>/ | owners/<name>/"""
        self.ensure_one()
        main = S3_FOLDERS.get(self.res_model, "misc")
        sub = ""
        rec = self.env[self.res_model].browse(self.res_id) if self.res_model else None
        if rec and rec.exists():
            if self.res_model == "rent.agreement":
                loc = rec.location_id.name or ""
                sub = ("%s_%s" % (rec.name or "", loc)).strip("_")
            elif self.res_model == "rent.license":
                sub = rec.license_number or rec.name or ""
            elif self.res_model == "rent.owner":
                sub = rec.name or ""
        sub = re.sub(r"[\r\n\t/]+", "-", (sub or "unsorted")).strip()
        return "%s/%s/" % (main, sub)

    @api.model
    def _clean_filename(self, file_name):
        name = (file_name or "document.pdf").replace(" ", "_")
        name = re.sub(r"[\r\n\t/]+", "-", name)
        if not name.lower().endswith(".pdf"):
            name += ".pdf"
        return name

    @api.model
    def _upload_key(self, res_model, res_id, file_name):
        rec = self.new({"res_model": res_model, "res_id": int(res_id)})
        return "%s%s_%s" % (rec._s3_prefix(), uuid.uuid4().hex,
                            self._clean_filename(file_name))

    def _compute_record_ref(self):
        for rec in self:
            ref = False
            if rec.res_model and rec.res_id:
                target = self.env[rec.res_model].browse(rec.res_id)
                ref = target if target.exists() else False
            rec.record_ref = ref

    # ---- create: upload to S3, keep only the key ------------------------
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            file_b64 = vals.pop("file", None)
            if file_b64:
                data = base64.b64decode(file_b64)
                file_name = vals.get("file_name") or "document.pdf"
                key = self._upload_key(vals.get("res_model"), vals.get("res_id", 0), file_name)
                self._s3_client().put_object(
                    Bucket=self._s3_bucket(), Key=key, Body=data,
                    ContentType="application/pdf")
                vals.update({"s3_key": key, "file_name": self._clean_filename(file_name),
                             "name": vals.get("name") or file_name})
            elif not vals.get("s3_key"):
                raise UserError(_("Select a PDF file to upload."))
        return super().create(vals_list)

    def write(self, vals):
        """Item 1: picking a new file on an existing row replaces the S3 object."""
        file_b64 = vals.pop("file", None)
        res = super().write(vals)
        if file_b64:
            for rec in self:
                data = base64.b64decode(file_b64)
                new_key = self._upload_key(rec.res_model, rec.res_id,
                                           vals.get("file_name") or rec.file_name)
                rec._s3_client().put_object(
                    Bucket=rec._s3_bucket(), Key=new_key, Body=data,
                    ContentType="application/pdf")
                old = rec.s3_key
                rec.s3_key = new_key
                if old:
                    try:
                        rec._s3_client().delete_object(Bucket=rec._s3_bucket(), Key=old)
                    except Exception as e:
                        _logger.warning("S3 delete failed for %s: %s", old, e)
        return res

    def action_view(self):
        """Open the PDF inline in a new tab — no download needed."""
        self.ensure_one()
        if not self.s3_key:
            raise UserError(_("No S3 file linked to this record."))
        url = self._s3_client().generate_presigned_url(
            "get_object",
            Params={"Bucket": self._s3_bucket(), "Key": self.s3_key,
                    "ResponseContentDisposition": "inline"},
            ExpiresIn=3600)
        return {"type": "ir.actions.act_url", "url": url, "target": "new"}

    def action_download(self):
        """Fresh presigned S3 link (never stored)."""
        self.ensure_one()
        if not self.s3_key:
            raise UserError(_("No S3 file linked to this record."))
        url = self._s3_client().generate_presigned_url(
            "get_object",
            Params={"Bucket": self._s3_bucket(), "Key": self.s3_key},
            ExpiresIn=3600)
        return {"type": "ir.actions.act_url", "url": url, "target": "new"}

    def unlink(self):
        for rec in self:
            if rec.s3_key:
                try:
                    rec._s3_client().delete_object(Bucket=rec._s3_bucket(), Key=rec.s3_key)
                except Exception as e:
                    _logger.warning("S3 delete failed for %s: %s", rec.s3_key, e)
        return super().unlink()