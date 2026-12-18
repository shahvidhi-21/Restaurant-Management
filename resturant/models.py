from django.db import models

# Create your models here.
class Ingrident(models.Model):
    UNIT_CHOICES = [
        ('g', 'Gram'),
        ('ml', 'Milliliter'),
        ('pcs', 'Pieces')
    ]
    name=models.CharField(max_length=100,unique=True)
    unit=models.CharField(max_length=3, choices=UNIT_CHOICES)
    quantity=models.PositiveIntegerField(default=0)
    low_stock_threshold=models.PositiveIntegerField(default=10)

    def __str__(self):
        return self.name