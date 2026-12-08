

.. _userguide_model_v2_259_0:

######################
v2.259.0 Model Updates
######################

The following model updates were made during the ``v2.259.0`` Synapse release.

******************
Updated Properties
******************

``it:mitre:attack:data:component``
  The form had the following properties updated:


    The property ``datasource`` is no longer marked as read only.


    The property ``name`` is no longer marked as read only.



****************
Deprecated Types
****************

The following forms have been marked as deprecated:


* ``inet:web:acct``
* ``inet:web:action``
* ``inet:web:attachment``
* ``inet:web:channel``
* ``inet:web:chprofile``
* ``inet:web:file``
* ``inet:web:follows``
* ``inet:web:group``
* ``inet:web:instance``
* ``inet:web:logon``
* ``inet:web:member``
* ``inet:web:mesg``
* ``inet:web:post``
* ``inet:web:post:link``
* ``inet:whois:email``
* ``it:mitre:attack:data:component``
* ``it:mitre:attack:datasource``
* ``it:mitre:attack:flow``



*********************
Deprecated Properties
*********************

``inet:search:query``
  The form had the following property deprecated:

  ``acct``
    Deprecated. Please use :account.


``it:mitre:attack:technique``
  The form had the following property deprecated:

  ``data:components``
    Deprecated. An array of MITRE ATT&CK data components that detect the ATT&CK
    technique.

