"""WTForms for the admin UI."""

from __future__ import annotations

from flask_wtf import FlaskForm
from wtforms import (
    BooleanField,
    DateField,
    PasswordField,
    SelectMultipleField,
    StringField,
    SubmitField,
)
from wtforms.validators import URL, DataRequired, Email, Length, Optional
from wtforms.widgets import CheckboxInput, ListWidget


class ZenAccountForm(FlaskForm):
    label = StringField(
        "Label",
        validators=[DataRequired(), Length(max=100)],
        description="How this ZEN Master account is named in the console (e.g. 'Production').",
    )
    api_base = StringField(
        "API base URL",
        validators=[DataRequired(), URL(require_tld=False), Length(max=255)],
        description="Usually https://api.zen.zixi.com/v2.",
    )
    api_key = PasswordField(
        "API key",
        validators=[Optional(), Length(max=500)],
        description="Create one in ZEN Master under Settings → API Keys. Its role and tags "
        "decide what the console can see and change. Required when adding an account; "
        "leave blank on edit to keep the current key.",
        render_kw={"autocomplete": "off"},
    )
    api_key_expires_on = DateField(
        "API key expires on",
        validators=[Optional()],
        description="The key's Expiration Date in ZEN Master, which its API doesn't report. "
        "Admins see a warning from 30 days before. Update it when you paste a new key.",
    )
    events_key = PasswordField(
        "Events key",
        validators=[Optional(), Length(max=500)],
        description="Optional. ZEN Master shows its events log only to administrator keys, so "
        "create a second key with Read only and Administrator ticked and paste it here. "
        "The console uses it for nothing but reading events; it can't change anything. "
        "Blank: unchanged.",
        render_kw={"autocomplete": "off"},
    )
    events_key_expires_on = DateField(
        "Events key expires on", validators=[Optional()], description="Its Expiration Date."
    )
    remove_events_key = BooleanField("Remove the events key")
    admin_key = PasswordField(
        "Admin key",
        validators=[Optional(), Length(max=500)],
        description="Optional. Used only to plan and apply workbooks. A role-limited key sees "
        "only its role's tag, so it can't find or create the other access tags a workbook "
        "uses; ZEN Master lets only administrator keys do that. Create a key with "
        "Administrator ticked and Read only unticked. Blank: unchanged.",
        render_kw={"autocomplete": "off"},
    )
    admin_key_expires_on = DateField(
        "Admin key expires on", validators=[Optional()], description="Its Expiration Date."
    )
    remove_admin_key = BooleanField("Remove the admin key")
    submit = SubmitField("Save")


class UserForm(FlaskForm):
    email = StringField("Email", validators=[DataRequired(), Email(), Length(max=255)])
    password = PasswordField(
        "Password",
        validators=[Optional(), Length(min=8, max=255)],
        description="At least 8 characters. Leave blank on edit to keep the current password.",
        render_kw={"autocomplete": "new-password"},
    )
    is_admin = BooleanField("Admin")
    is_active = BooleanField("Active", default=True)
    submit = SubmitField("Save")


class MultiCheckboxField(SelectMultipleField):
    widget = ListWidget(prefix_label=False)
    option_widget = CheckboxInput()


class UserAccountsForm(FlaskForm):
    account_ids = MultiCheckboxField("ZEN accounts", coerce=int)
    submit = SubmitField("Save")
