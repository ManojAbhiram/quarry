from typing import Annotated

import aiosmtplib
from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, StringConstraints

from app.core.config import settings
from app.core.logger import logger
from app.core.rate_limit import limiter
from app.services.email import send_product_suggestion, smtp_configured


router = APIRouter(tags=["product suggestions"])


class ProductSuggestion(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    email: EmailStr
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=3000)]


@router.post("/product-suggestions", status_code=status.HTTP_201_CREATED)
async def submit_product_suggestion(suggestion: ProductSuggestion, request: Request):
    client = request.client.host if request.client else "unknown"
    retry = limiter.check(f"product-suggestions:{client}", 3, 600)
    if not retry:
        retry = limiter.check("product-suggestions", 30, 3600)
    if retry:
        raise HTTPException(429, "Too many suggestions. Please try again later.", headers={"Retry-After": str(retry)})

    if not smtp_configured():
        raise HTTPException(503, "Suggestions are temporarily unavailable. Please try again later.")
    try:
        recipient = validate_email(
            settings.SUGGESTIONS_ADMIN_EMAIL.strip() or settings.SMTP_USERNAME.strip(),
            check_deliverability=False,
        ).normalized
    except EmailNotValidError:
        logger.warning("Product suggestions require a valid admin email address.")
        raise HTTPException(503, "Suggestions are temporarily unavailable. Please try again later.") from None

    try:
        await send_product_suggestion(recipient, suggestion.name, suggestion.email, suggestion.message)
    except (aiosmtplib.SMTPException, OSError) as error:
        logger.warning("Product suggestion email failed: %s", type(error).__name__)
        raise HTTPException(502, "We couldn't send your suggestion. Please try again.") from None
    return {"status": "sent"}
