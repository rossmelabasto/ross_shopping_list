from django.db import migrations


class Migration(migrations.Migration):
    """An item can only be in a list of its own household.

    Django has no foreign keys of two columns, so this one is SQL. The code checks it first. This
    is the net for when the code is wrong.
    """

    dependencies = [("shopping", "0001_initial")]

    operations = [
        migrations.RunSQL(
            sql="""
            ALTER TABLE shopping_shoppinglist
                ADD CONSTRAINT list_household_id UNIQUE (household_id, id);
            ALTER TABLE shopping_item
                ADD CONSTRAINT item_list_same_household
                FOREIGN KEY (household_id, list_id)
                REFERENCES shopping_shoppinglist (household_id, id)
                DEFERRABLE INITIALLY DEFERRED;
            """,
            reverse_sql="""
            ALTER TABLE shopping_item DROP CONSTRAINT item_list_same_household;
            ALTER TABLE shopping_shoppinglist DROP CONSTRAINT list_household_id;
            """,
        ),
    ]
