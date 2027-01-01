from decimal import Decimal
from types import SimpleNamespace

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from materials.access import has_course_access
from materials.models import Course as CurrentCourse
from users.models import User as CurrentUser


class DualCurrencyMigrationTests(TransactionTestCase):
    migrate_from = [
        ("materials", "0004_course_is_published"),
        ("users", "0006_coursepurchase"),
    ]
    migrate_to = [
        ("materials", "0005_course_dual_currency_prices"),
        # Runtime access code uses the current CoursePurchase schema. Keep the
        # historical dual-currency target while migrating users through the
        # latest access-grant fields before exercising that code.
        ("users", "0010_coursepurchase_granted_by_coursepurchase_status_and_more"),
    ]

    def setUp(self):
        super().setUp()
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        old_apps = executor.loader.project_state(self.migrate_from).apps

        User = old_apps.get_model("users", "User")
        Course = old_apps.get_model("materials", "Course")
        Payment = old_apps.get_model("users", "Payment")
        CoursePurchase = old_apps.get_model("users", "CoursePurchase")

        owner = User.objects.create(email="owner@example.test", password="unused")
        buyer = User.objects.create(email="buyer@example.test", password="unused")
        self.course_price = Decimal("123.45")
        self.payment_amount = Decimal("67.89")
        self.payment_status = "paid"

        course = Course.objects.create(
            owner_id=owner.pk,
            name="Migration test course",
            price=self.course_price,
            description="Migration test",
            is_published=True,
        )
        payment = Payment.objects.create(
            user_id=buyer.pk,
            course_id=course.pk,
            amount=self.payment_amount,
            payment_method="stripe",
            status=self.payment_status,
            stripe_session_id="cs_migration_test",
        )
        purchase = CoursePurchase.objects.create(
            user_id=buyer.pk,
            course_id=course.pk,
            payment_id=payment.pk,
        )
        self.course_id = course.pk
        self.payment_id = payment.pk
        self.purchase_id = purchase.pk
        self.buyer_id = buyer.pk

        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_to)

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_forward_and_reverse_preserve_legacy_records(self):
        executor = MigrationExecutor(connection)
        new_apps = executor.loader.project_state(self.migrate_to).apps
        Course = new_apps.get_model("materials", "Course")
        Payment = new_apps.get_model("users", "Payment")
        CoursePurchase = new_apps.get_model("users", "CoursePurchase")

        course = Course.objects.get(pk=self.course_id)
        payment = Payment.objects.get(pk=self.payment_id)
        purchase = CoursePurchase.objects.get(pk=self.purchase_id)

        self.assertEqual(course.price, self.course_price)
        self.assertEqual(course.price_czk, self.course_price)
        self.assertIsNone(course.price_eur)
        self.assertEqual(payment.amount, self.payment_amount)
        self.assertEqual(payment.status, self.payment_status)
        self.assertIsNone(payment.currency)
        self.assertEqual(purchase.pk, self.purchase_id)
        self.assertEqual(purchase.payment_id, self.payment_id)
        self.assertEqual(purchase.course_id, self.course_id)
        self.assertEqual(purchase.user_id, self.buyer_id)
        request = SimpleNamespace(user=CurrentUser.objects.get(pk=self.buyer_id))
        self.assertTrue(
            has_course_access(request, CurrentCourse.objects.get(pk=self.course_id))
        )

        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        old_apps = executor.loader.project_state(self.migrate_from).apps
        LegacyCourse = old_apps.get_model("materials", "Course")
        LegacyPayment = old_apps.get_model("users", "Payment")
        LegacyPurchase = old_apps.get_model("users", "CoursePurchase")

        legacy_course = LegacyCourse.objects.get(pk=self.course_id)
        legacy_payment = LegacyPayment.objects.get(pk=self.payment_id)
        legacy_purchase = LegacyPurchase.objects.get(pk=self.purchase_id)
        self.assertEqual(legacy_course.price, self.course_price)
        self.assertEqual(legacy_payment.amount, self.payment_amount)
        self.assertEqual(legacy_payment.status, self.payment_status)
        self.assertEqual(legacy_purchase.payment_id, self.payment_id)
        self.assertEqual(legacy_purchase.course_id, self.course_id)
        self.assertEqual(legacy_purchase.user_id, self.buyer_id)
