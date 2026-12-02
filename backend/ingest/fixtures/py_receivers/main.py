"""Entry point for the receiver-pattern fixture app.

Imports every pattern module so none of them is a file ghost; each
module drives its own pattern at the top level.
"""

import assigned
import chained
import chained_attr
import factory
import imported
import qualified
import same

if __name__ == "__main__":
    # The imports are the point: importing a module keeps it from being
    # a file ghost. Referencing them here keeps the imports used.
    _ = (assigned, chained, chained_attr, factory, imported, qualified,
         same)
